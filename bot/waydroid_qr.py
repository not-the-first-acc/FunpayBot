import asyncio
import logging
import os
import tempfile

log = logging.getLogger(__name__)


class WaydroidQRApprover:
    """Управляет профилями сессий Riot Mobile в Waydroid и подтверждает вход по QR."""

    RIOT_PACKAGE = "com.riotgames.mobile.leagueclient"
    DATA_DIR = f"/data/data/{RIOT_PACKAGE}"
    PROFILES_DIR = "/data/local/tmp/riot_profiles"

    def __init__(
        self,
        waydroid_ip: str = "192.168.240.112",
        video_device: str = "/dev/video0",
        tap_profile: tuple[int, int] = (970, 2100),
        tap_scan: tuple[int, int] = (980, 140),
        tap_confirm: tuple[int, int] = (540, 1550),
        scan_wait_seconds: float = 4.0,
    ) -> None:
        self.target = f"{waydroid_ip}:5555"
        self.video_device = video_device
        self.tap_profile = tap_profile
        self.tap_scan = tap_scan
        self.tap_confirm = tap_confirm
        self.scan_wait_seconds = scan_wait_seconds
        self._lock = asyncio.Lock()

    async def _run(self, *cmd: str) -> tuple[int, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
        return proc.returncode, stdout, stderr

    async def _ensure_adb_root(self) -> None:
        await self._run("adb", "connect", self.target)
        await self._run("adb", "-s", self.target, "root")
        await asyncio.sleep(0.5)
        await self._run("adb", "connect", self.target)

    async def save_profile(self, account_id: int) -> None:
        """Сохраняет текущую авторизованную сессию Riot Mobile в профиль account_id."""
        async with self._lock:
            await self._ensure_adb_root()
            await self._run("adb", "-s", self.target, "shell", "am", "force-stop", self.RIOT_PACKAGE)
            profile_path = f"{self.PROFILES_DIR}/acc_{account_id}"
            cmd = (
                f"mkdir -p {profile_path} && "
                f"rm -rf {profile_path}/* && "
                f"cp -a {self.DATA_DIR}/. {profile_path}/"
            )
            rc, _, err = await self._run("adb", "-s", self.target, "shell", "sh", "-c", cmd)
            if rc != 0:
                raise RuntimeError(f"Не удалось сохранить профиль #{account_id}: {err.decode(errors='ignore')}")

    async def _switch_profile(self, account_id: int) -> None:
        """Подменяет папку данных Riot Mobile на сохранённую сессию account_id с сохранением UID."""
        profile_path = f"{self.PROFILES_DIR}/acc_{account_id}"
        check_rc, _, _ = await self._run("adb", "-s", self.target, "shell", f"[ -d {profile_path} ]")
        if check_rc != 0:
            raise RuntimeError(
                f"Профиль для аккаунта #{account_id} не найден. "
                f"Войдите в него в Waydroid и выполните /save_qr_profile {account_id}"
            )

        await self._run("adb", "-s", self.target, "shell", "am", "force-stop", self.RIOT_PACKAGE)
        # Узнаём владельца (UID:GID) папки приложения, чтобы Android не сбросил права после копирования
        cmd = (
            f"OWNER=$(stat -c '%u:%g' {self.DATA_DIR}) && "
            f"rm -rf {self.DATA_DIR}/* && "
            f"cp -a {profile_path}/. {self.DATA_DIR}/ && "
            f"chown -R $OWNER {self.DATA_DIR}"
        )
        rc, _, err = await self._run("adb", "-s", self.target, "shell", "sh", "-c", cmd)
        if rc != 0:
            raise RuntimeError(f"Ошибка переключения на профиль #{account_id}: {err.decode(errors='ignore')}")

    async def approve(self, qr_png_bytes: bytes, account_id: int | None = None) -> bytes | None:
        """Переключает профиль (если передан account_id), сканирует QR и нажимает «Разрешить»."""
        async with self._lock:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp.write(qr_png_bytes)
                qr_path = tmp.name

            ffmpeg_proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-loglevel", "error", "-loop", "1", "-re",
                "-i", qr_path, "-f", "v4l2", "-vcodec", "rawvideo",
                "-pix_fmt", "yuv420p", self.video_device,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )

            try:
                await self._ensure_adb_root()
                if account_id is not None:
                    await self._switch_profile(account_id)

                await self._run("adb", "-s", self.target, "shell", "input", "keyevent", "KEYCODE_WAKEUP")
                await self._run(
                    "adb", "-s", self.target, "shell", "monkey",
                    "-p", self.RIOT_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1",
                )
                await asyncio.sleep(3.0)

                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_profile[0]), str(self.tap_profile[1]),
                )
                await asyncio.sleep(1.0)

                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_scan[0]), str(self.tap_scan[1]),
                )
                await asyncio.sleep(self.scan_wait_seconds)

                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_confirm[0]), str(self.tap_confirm[1]),
                )
                await asyncio.sleep(1.5)

                rc, screen_bytes, _ = await self._run(
                    "adb", "-s", self.target, "exec-out", "screencap", "-p"
                )
                return screen_bytes if rc == 0 else None
            finally:
                if ffmpeg_proc.returncode is None:
                    ffmpeg_proc.terminate()
                    try:
                        await asyncio.wait_for(ffmpeg_proc.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        ffmpeg_proc.kill()
                if os.path.exists(qr_path):
                    os.remove(qr_path)
