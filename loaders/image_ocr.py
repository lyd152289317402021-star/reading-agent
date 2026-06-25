"""图片 OCR：直接调 macOS 系统 Vision 框架（免费、本地、中文准）。

只用 pyobjc 调系统 API，不依赖 tesseract / 联网 / 模型下载。

设计：
- 输入 .png / .jpg / .jpeg / .gif / .bmp / .tif / .tiff / .webp / .heic / .heif
- 输出按从上到下、从左到右排序的纯文本
- 抽取结果按 (路径 + mtime) 哈希缓存到 data/cache/image_ocr/，下次跳过
- 抽不出来文字返回空串，调用方负责处理"空"语义
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

SUPPORTED_IMG_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"}


def _cache_key(img_path: Path) -> str:
    mtime = img_path.stat().st_mtime
    raw = f"{img_path.resolve()}|{int(mtime)}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _run_vision_ocr(img_path: Path) -> Optional[str]:
    """调 macOS Vision 框架 OCR。失败返回 None。"""
    try:
        import Quartz
        import Vision
        from Foundation import NSURL
    except ImportError:
        logger.error(
            "未安装 pyobjc Vision 框架。运行："
            "`.venv/bin/python -m pip install pyobjc-framework-Vision pyobjc-framework-Quartz` 后重试。"
        )
        return None

    # 读图片
    url = NSURL.fileURLWithPath_(str(img_path))
    source = Quartz.CGImageSourceCreateWithURL(url, None)
    if source is None:
        logger.warning("无法读取图片：%s", img_path)
        return None
    cg_image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)
    if cg_image is None:
        logger.warning("CGImage 为空：%s", img_path)
        return None

    # 同步 OCR：用 performRequests:error: 在主线程跑，回调里收集 observation
    results: list = []
    error_box: List[str] = []

    def _handler(request, error):
        if error is not None:
            error_box.append(str(error))
            return
        observations = request.results() or []
        for obs in observations:
            top = obs.topCandidates_(1)
            if top is None or len(top) == 0:
                continue
            text = top[0].string()
            bbox = obs.boundingBox()
            # bbox: NSRect ((x, y), (w, h))，Vision 坐标 y 从下到上
            x = bbox.origin.x
            y = bbox.origin.y
            results.append((y, x, str(text)))

    request = Vision.VNRecognizeTextRequest.alloc().initWithCompletionHandler_(_handler)
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    request.setRecognitionLanguages_(["zh-Hans", "zh-Hant", "en-US"])

    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg_image, None)
    success, perform_err = handler.performRequests_error_([request], None)
    if not success:
        logger.warning("Vision 请求失败 %s：%s", img_path.name, perform_err)
        return None
    if error_box:
        logger.warning("Vision 回调错误 %s：%s", img_path.name, error_box[0])
        return None

    if not results:
        return ""

    # 排序：先按 y 降序（高在前），同 y 按 x 升序
    results.sort(key=lambda r: (-r[0], r[1]))
    # 简单段落分隔：相邻 y 差 > 0.02 算新段落
    lines: List[str] = []
    last_y = None
    for y, _x, text in results:
        if last_y is not None and abs(last_y - y) > 0.02:
            lines.append("")
        lines.append(text)
        last_y = y
    return "\n".join(lines)


def extract_image_text(img_path: Path, cache_dir: Path) -> Optional[str]:
    """OCR 图片。命中缓存直接返回；失败返回 None；扫描空白返回 ''。"""
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = _cache_key(img_path)
    cache_file = cache_dir / f"{img_path.stem}-{key}.txt"

    if cache_file.exists():
        logger.debug("使用图片 OCR 缓存：%s", cache_file.name)
        return cache_file.read_text(encoding="utf-8")

    text = _run_vision_ocr(img_path)
    if text is None:
        return None
    if not text.strip():
        logger.info("图片 %s OCR 抽出 0 字符（可能是无文字图，或纯图表）。", img_path.name)
        return ""

    cache_file.write_text(text, encoding="utf-8")
    logger.info("图片 OCR 完成并缓存：%s（%d 字符 -> %s）",
                img_path.name, len(text), cache_file.name)
    return text
