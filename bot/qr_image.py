"""Безопасная обработка изображения: найти и обрезать QR без чтения его содержимого."""


def extract_qr_crop(image_bytes: bytes, padding: int = 72, output_side: int = 640) -> bytes | None:
    """Вернёт PNG с QR-кодом и белым полем либо None, если QR не найден.

    Payload не декодируется и не сохраняется на диск.
    """
    import cv2
    import numpy as np

    encoded = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if image is None:
        return None

    detected, points = cv2.QRCodeDetector().detect(image)
    if not detected or points is None:
        return None

    corners = np.asarray(points, dtype=np.float32).reshape(4, 2)
    sums = corners.sum(axis=1)
    diffs = np.diff(corners, axis=1).reshape(4)
    ordered = np.array([
        corners[np.argmin(sums)],
        corners[np.argmin(diffs)],
        corners[np.argmax(sums)],
        corners[np.argmax(diffs)],
    ], dtype=np.float32)

    target = np.array([
        [0, 0], [output_side - 1, 0],
        [output_side - 1, output_side - 1], [0, output_side - 1],
    ], dtype=np.float32)
    transform = cv2.getPerspectiveTransform(ordered, target)
    square = cv2.warpPerspective(image, transform, (output_side, output_side),
                                 flags=cv2.INTER_CUBIC,
                                 borderMode=cv2.BORDER_CONSTANT,
                                 borderValue=(255, 255, 255))
    padded = cv2.copyMakeBorder(square, padding, padding, padding, padding,
                                cv2.BORDER_CONSTANT, value=(255, 255, 255))
    success, png = cv2.imencode(".png", padded)
    return png.tobytes() if success else None
