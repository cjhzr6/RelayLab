"""听觉工具：语音转文字（faster-whisper，懒加载 tiny 模型）。"""
import os

import config

_model = None


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel
        _model = WhisperModel("tiny", device="cpu", compute_type="int8")
    return _model


def transcribe_audio(path):
    full = path if os.path.isabs(path) else os.path.abspath(os.path.join(config.PROJECT_DIR, path))
    if not os.path.isfile(full):
        return f"音频文件不存在：{path}"
    try:
        model = _get_model()
        segments, info = model.transcribe(full)
        text = "".join(s.text for s in segments).strip()
        head = f"识别（语言 {info.language}, 置信 {info.language_probability:.2f}）"
        return f"{head}：\n{text}" if text else f"{head}：未识别到语音"
    except Exception as e:  # noqa: BLE001
        return f"语音识别失败：{e}"


HANDLERS = {"transcribe_audio": transcribe_audio}
