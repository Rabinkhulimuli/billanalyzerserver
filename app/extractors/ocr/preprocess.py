"""Image pre-processing for OCR using Pillow + numpy only."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageOps


def to_grayscale(image: Image.Image) -> Image.Image:
    if image.mode == "L":
        return image
    return ImageOps.grayscale(image)


def estimate_skew_angle(image: Image.Image, max_angle: float = 4.0, step: float = 1.0) -> float:
    """Estimate text skew via horizontal projection-profile variance."""
    gray = to_grayscale(image)
    if gray.width > 900:
        ratio = 900 / gray.width
        gray = gray.resize((900, max(1, int(gray.height * ratio))), Image.Resampling.BILINEAR)
    best_angle = 0.0
    best_score = -1.0
    angle = -max_angle
    while angle <= max_angle + 1e-9:
        rotated = gray.rotate(
            angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=255
        )
        profile = (np.asarray(rotated, dtype=np.uint8) < 160).sum(axis=1).astype(np.float64)
        score = float(np.var(profile))
        if score > best_score:
            best_score = score
            best_angle = angle
        angle += step
    return best_angle


def otsu_threshold(image: Image.Image) -> int:
    gray = to_grayscale(image)
    histogram = np.asarray(gray.histogram(), dtype=np.float64)
    total = histogram.sum()
    if total == 0:
        return 127
    probabilities = histogram / total
    cumulative = np.cumsum(probabilities)
    cumulative_mean = np.cumsum(probabilities * np.arange(256))
    global_mean = cumulative_mean[-1]
    denominator = cumulative * (1.0 - cumulative)
    denominator[denominator == 0] = 1e-12
    between_class = (global_mean * cumulative - cumulative_mean) ** 2 / denominator
    return int(np.argmax(between_class))


def preprocess_for_ocr(image: Image.Image, *, deskew: bool = True) -> Image.Image:
    """Grayscale, deskew, autocontrast and threshold a receipt photo."""
    image = ImageOps.exif_transpose(image)
    gray = to_grayscale(image)
    if deskew:
        angle = estimate_skew_angle(gray)
        if abs(angle) >= 0.5:
            gray = gray.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    gray = ImageOps.autocontrast(gray)
    threshold = otsu_threshold(gray)
    return gray.point(lambda value: 255 if value > threshold else 0, mode="L")
