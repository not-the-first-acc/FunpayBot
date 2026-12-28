import asyncio
import logging
import os
import tempfile

log = logging.getLogger(__name__)


class WaydroidQRApprover:
    """Управляет профилями Riot Mobile в redroid и подменяет камеру через VCAM (virtual.mp4)."""

    RIOT_PACKAGE = "com.riotgames.mobile.leagueconnect"
    RIOT_ACTIVITY = f"{RIOT_PACKAGE}/.ui.MainActivity"
    DATA_DIR = f"/data/data/{RIOT_PACKAGE}"
    PROFILES_DIR = "/data/local/tmp/riot_profiles"
    VCAM_DIR = "/sdcard/DCIM/Camera1"
    VCAM_VIDEO = f"{VCAM_DIR}/virtual.mp4"

    def __init__(
        self,
        waydroid_ip: str = "android",
        video_device: str = "/dev/video0",
        tap_profile: tuple[int, int] = (970, 2100),
        tap_scan: tuple[int, int] = (987, 174),
        tap_confirm: tuple[int, int] = (540, 1550),
        scan_wait_seconds: float = 5.0,
        tap_ok: tuple[int, int] = (950, 1150),
    ) -> None:
        self.target = f"{waydroid_ip}:5555" if ":" not in waydroid_ip else waydroid_ip
        self.video_device = video_device
        self.tap_profile = tap_profile
        self.tap_scan = tap_scan
        self.tap_confirm = tap_confirm
        self.scan_wait_seconds = scan_wait_seconds
        self.tap_ok = tap_ok
        self._lock = asyncio.Lock()

    async def _run(self, *cmd: str, timeout: float = 20.0) -> tuple[int, bytes, bytes]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode or 0, stdout, stderr
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"Таймаут выполнения команды: {' '.join(cmd)}")

    async def _ensure_adb_root(self) -> None:
        rc, out, err = await self._run("adb", "connect", self.target)
        output = (out + err).decode(errors="ignore").lower()
        if rc != 0 or ("connected" not in output and "already" not in output):
            raise RuntimeError(f"Не удалось подключиться по ADB к {self.target}: {output.strip()}")

        await self._run("adb", "-s", self.target, "root")
        await asyncio.sleep(0.5)
        await self._run("adb", "connect", self.target)

    async def save_profile(self, account_id: int) -> None:
        """Сохраняет только данные сессии (shared_prefs, databases, files) без системного кэша."""
        async with self._lock:
            await self._ensure_adb_root()
            await self._run("adb", "-s", self.target, "shell", "am", "force-stop", self.RIOT_PACKAGE)
            profile_path = f"{self.PROFILES_DIR}/acc_{account_id}"
            cmd = (
                f"mkdir -p {profile_path} && "
                f"find {profile_path} -mindepth 1 -delete && "
                f"for d in shared_prefs databases files; do "
                f"[ -d {self.DATA_DIR}/$d ] && cp -a {self.DATA_DIR}/$d {profile_path}/; "
                f"done"
            )
            rc, _, err = await self._run("adb", "-s", self.target, "shell", cmd)
            if rc != 0:
                raise RuntimeError(f"Не удалось сохранить профиль #{account_id}: {err.decode(errors='ignore')}")

    async def _switch_profile(self, account_id: int) -> None:
        """Подменяет только данные сессии без удаления cache/code_cache."""
        profile_path = f"{self.PROFILES_DIR}/acc_{account_id}"
        check_rc, _, _ = await self._run("adb", "-s", self.target, "shell", f"[ -d {profile_path} ]")
        if check_rc != 0:
            raise RuntimeError(
                f"Профиль для аккаунта #{account_id} не найден. "
                f"Войдите в него в Android и выполните /save_qr_profile {account_id}"
            )

        await self._run("adb", "-s", self.target, "shell", "am", "force-stop", self.RIOT_PACKAGE)
        cmd = (
            f"OWNER=$(stat -c '%u:%g' {self.DATA_DIR}) && "
            f"for d in shared_prefs databases files; do "
            f"rm -rf {self.DATA_DIR}/$d && "
            f"[ -d {profile_path}/$d ] && cp -a {profile_path}/$d {self.DATA_DIR}/; "
            f"done && "
            f"chown -R $OWNER {self.DATA_DIR} && "
            f"restorecon -R {self.DATA_DIR}"
        )
        rc, _, err = await self._run("adb", "-s", self.target, "shell", cmd)
        if rc != 0:
            raise RuntimeError(f"Ошибка переключения на профиль #{account_id}: {err.decode(errors='ignore')}")

    async def approve(self, qr_png_bytes: bytes, account_id: int | None = None) -> bytes | None:
        """Конвертирует QR в virtual.mp4 для VCAM, переключает профиль и подтверждает вход."""
        async with self._lock:
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_png:
                tmp_png.write(qr_png_bytes)
                qr_png_path = tmp_png.name

            with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp_mp4:
                qr_mp4_path = tmp_mp4.name

            try:
                # Генерируем 2-секундный MP4-ролик 640x480 из картинки QR для модуля VCAM
                rc_ff, _, err_ff = await self._run(
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-loop", "1", "-i", qr_png_path,
                    "-c:v", "libx264", "-t", "2", "-pix_fmt", "yuv420p",
                    "-vf", "scale=640:480", qr_mp4_path,
                )
                if rc_ff != 0:
                    raise RuntimeError(f"Ошибка генерации virtual.mp4: {err_ff.decode(errors='ignore')}")

                await self._ensure_adb_root()

                # Загружаем видео с QR-кодом в папку перехвата VCAM внутри Android
                await self._run("adb", "-s", self.target, "shell", f"mkdir -p {self.VCAM_DIR}")
                rc_push, _, err_push = await self._run(
                    "adb", "-s", self.target, "push", qr_mp4_path, self.VCAM_VIDEO
                )
                if rc_push != 0:
                    raise RuntimeError(f"Не удалось загрузить virtual.mp4 в Android: {err_push.decode(errors='ignore')}")

                if account_id is not None:
                    await self._switch_profile(account_id)

                await self._run("adb", "-s", self.target, "shell", "input", "keyevent", "KEYCODE_WAKEUP")
                await self._run("adb", "-s", self.target, "shell", "input", "keyevent", "KEYCODE_HOME")
                await asyncio.sleep(0.5)

                rc_start, _, err_start = await self._run(
                    "adb", "-s", self.target, "shell",
                    "am", "start", "-n", self.RIOT_ACTIVITY,
                )
                if rc_start != 0:
                    raise RuntimeError(
                        f"Не удалось запустить {self.RIOT_ACTIVITY}: {err_start.decode(errors='ignore')}"
                    )
                await asyncio.sleep(10.0)

                # Закрываем всплывающее окно Google Play Services (кнопка OK)
                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_ok[0]), str(self.tap_ok[1]),
                )
                await asyncio.sleep(1.5)

                # Нажимаем на иконку QR-сканера в правом верхнем углу News Feed
                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_scan[0]), str(self.tap_scan[1]),
                )
                await asyncio.sleep(self.scan_wait_seconds)

                # Нажимаем кнопку подтверждения входа («Разрешить / Approve»)
                await self._run(
                    "adb", "-s", self.target, "shell", "input", "tap",
                    str(self.tap_confirm[0]), str(self.tap_confirm[1]),
                )
                await asyncio.sleep(1.5)

                await self._run("adb", "-s", self.target, "shell", "screencap", "-p", "/sdcard/result.png")
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_scr:
                    scr_path = tmp_scr.name
                try:
                    rc, _, _ = await self._run("adb", "-s", self.target, "pull", "/sdcard/result.png", scr_path)
                    if rc == 0 and os.path.exists(scr_path):
                        with open(scr_path, "rb") as f:
                            return f.read()
                    return None
                finally:
                    if os.path.exists(scr_path):
                        os.remove(scr_path)
            finally:
                for p in (qr_png_path, qr_mp4_path):
                    if os.path.exists(p):
                        os.remove(p)