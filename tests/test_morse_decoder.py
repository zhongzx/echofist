import numpy as np

from echofist.core import morse_decoder as md
from echofist.core.audio_generation import generate_cw_wave
from echofist.core.morse_decoder import MorseDecoder, MorseStreamDecoder


def _normalize_text(text: str) -> str:
    return " ".join(str(text).strip().split())


def test_morse_decoder_decodes_simple_text() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.35,
    )

    decoder = MorseDecoder()
    text, confidence = decoder.decode(audio)

    assert "CQ" in _normalize_text(text)
    assert 0.0 <= float(confidence) <= 1.0


def test_morse_decoder_is_robust_to_light_noise() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.30,
    )
    rng = np.random.default_rng(0)
    noisy = (audio + 0.02 * rng.standard_normal(audio.size).astype(np.float32)).astype(
        np.float32,
        copy=False,
    )

    decoder = MorseDecoder()
    text, _confidence = decoder.decode(noisy)
    assert "CQ" in _normalize_text(text)


def test_morse_stream_decoder_emits_incremental_text() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.35,
    )

    stream = MorseStreamDecoder(
        decoder=MorseDecoder(),
        analysis_window_s=1.0,
        stable_delay_s=0.15,
        max_buffer_s=3.0,
    )

    parts: list[str] = []
    hop = 512
    for i in range(0, int(audio.size), hop):
        chunk = audio[i : i + hop]
        result = stream.feed(chunk)
        if result.text:
            parts.append(result.text)

    full_text = _normalize_text("".join(parts))
    assert "CQ" in full_text


def test_morse_decoder_does_not_spam_on_noise() -> None:
    rng = np.random.default_rng(0)
    noise = (0.05 * rng.standard_normal(12000 * 2)).astype(np.float32, copy=False)
    decoder = MorseDecoder()
    text, confidence = decoder.decode(noise)
    assert _normalize_text(text) == ""
    assert 0.0 <= float(confidence) <= 1.0


def test_text_score_penalizes_repeated_single_char_with_spaces() -> None:
    score = md._score_decoded_text("E E E E E E E E E E")
    assert 0.0 <= float(score) <= 1.0
    assert float(score) < 0.35


def test_text_score_keeps_short_reasonable_tokens() -> None:
    score = md._score_decoded_text("CQ CQ DE")
    assert 0.0 <= float(score) <= 1.0
    assert float(score) >= 0.35


def test_text_score_penalizes_repeated_bigrams() -> None:
    score = md._score_decoded_text("TZTZTZTZTZTZTZTZ")
    assert float(score) < 0.35


def test_text_score_penalizes_run_length_3_noise() -> None:
    score = md._score_decoded_text("1JT9 1OT2T9MQQQ TTTMMTQI6E11OM")
    assert 0.0 <= float(score) <= 1.0
    assert float(score) < 1.0


def test_gglike_decode_mono_decodes_simple_text() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.35,
    )
    res = md.gglike_decode_mono(
        audio,
        sample_rate=12000,
        wpm_min=12,
        wpm_max=25,
    )
    assert 0.0 <= float(res.cost) <= 1.0
    assert 0.0 <= float(res.confidence) <= 1.0
    assert 400.0 <= float(res.pitch_hz) <= 900.0
    assert _normalize_text(res.text) != ""
    assert float(res.cost) < 0.6


def test_gg_decode_mono_decodes_simple_text() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.35,
    )
    res = md.gg_decode_mono(
        audio,
        sample_rate=12000,
        history_s=1.2,
        freq_min_hz=200.0,
        freq_max_hz=1200.0,
    )
    assert 0.0 <= float(res.cost) <= 1.0
    assert 0.0 <= float(res.confidence) <= 1.0
    assert 400.0 <= float(res.pitch_hz) <= 900.0
    assert _normalize_text(res.text) != ""


def test_gg_stream_decoder_emits_incremental_text() -> None:
    audio = generate_cw_wave(
        "CQ",
        wpm=18.0,
        tone_hz=600.0,
        sample_rate=12000,
        gain=0.35,
    )
    dec = md.GgMorseStreamDecoder(sample_rate_in=12000, history_s=1.2)
    parts: list[str] = []
    hop = 1024
    for i in range(0, int(audio.size), hop):
        chunk = audio[i : i + hop]
        out = dec.feed(chunk)
        if out.text:
            parts.append(out.text)
    tail = dec.flush(tail_s=1.2)
    if tail.text:
        parts.append(tail.text)
    full = _normalize_text("".join(parts))
    assert "CQ" in full
