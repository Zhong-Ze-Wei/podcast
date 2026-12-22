"""说话人真名只在置信度达标时才替换，低置信度保留 SpeakerN。"""
from app.services.local_asr_service import apply_speaker_names


def test_apply_names_only_above_threshold_keeps_low_confidence_labels():
    text = "[Speaker1] 你好，[Speaker2] 再见"
    segments = [
        {"speaker": "Speaker1", "text": "[Speaker1] 你好"},
        {"speaker": "Speaker2", "text": "[Speaker2] 再见"},
    ]
    resolution = {"speakers": {
        "Speaker1": {"name": "张三", "confidence": 0.9},
        "Speaker2": {"name": "李四", "confidence": 0.4},
    }}
    out_text, out_segments = apply_speaker_names(text, segments, resolution)
    assert "[张三]" in out_text and "李四" not in out_text
    assert "[Speaker2]" in out_text
    assert out_segments[0]["speaker"] == "张三"
    assert out_segments[1]["speaker"] == "Speaker2"
