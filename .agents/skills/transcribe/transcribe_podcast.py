#!/usr/bin/env python3
"""
Podcast/audio transcription script.

Engine priority: Qwen3-ASR (if available) > whisper.cpp (fallback).

Supports two modes:
1. RSS feed: Download audio from podcast RSS feed and transcribe
2. Local audio: Transcribe a local audio file directly

Usage:
    # From RSS feed (--output-dir is required)
    python .codex/skills/transcribe/transcribe_podcast.py --rss "https://example.com/feed.xml" --count 1 --output-dir investment/洪灏/

    # From local audio file
    python .codex/skills/transcribe/transcribe_podcast.py --audio ~/Downloads/episode.mp3 --title "Episode Title" --show "Show Name" --output-dir investment/卢麒元/

    # Force whisper engine
    python .codex/skills/transcribe/transcribe_podcast.py --audio file.mp3 --engine whisper --model base --title T --show S --output-dir out/
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

# Project root (find git root, works regardless of script location)
def _find_project_root() -> Path:
    p = Path(__file__).resolve().parent
    while p != p.parent:
        if (p / ".git").exists():
            return p
        p = p.parent
    return Path(__file__).resolve().parent

PROJECT_ROOT = _find_project_root()
SOURCES_JSONL = PROJECT_ROOT / "sources" / "sources.jsonl"

# Load .env from project root
_env_file = PROJECT_ROOT / ".env"
if _env_file.exists():
    from dotenv import load_dotenv
    load_dotenv(_env_file)

# Whisper model search paths (MODELS_DIR/whisper-cpp takes highest priority)
MODEL_SEARCH_PATHS = []
if os.environ.get("MODELS_DIR"):
    MODEL_SEARCH_PATHS.append(Path(os.environ["MODELS_DIR"]).expanduser() / "whisper-cpp")
MODEL_SEARCH_PATHS += [
    Path.home() / ".cache" / "whisper-cpp",
    Path("/opt/homebrew/share/whisper-cpp"),
    Path("/usr/local/share/whisper-cpp"),
    PROJECT_ROOT / "models",
]

# whisper-cli binary
WHISPER_CLI = shutil.which("whisper-cli") or "whisper-cli"

# Qwen3-ASR model path
QWEN3_MODEL_NAME = "Qwen3-ASR-0.6B"
QWEN3_MLX_MODEL_ID = "mlx-community/Qwen3-ASR-0.6B-bf16"


def find_qwen3_model() -> str | None:
    """Find Qwen3-ASR model directory."""
    explicit_model = os.environ.get("QWEN3_ASR_MODEL")
    if explicit_model:
        candidate = Path(explicit_model).expanduser()
        if candidate.exists():
            return str(candidate.resolve())
    models_dir = os.environ.get("MODELS_DIR")
    if models_dir:
        # Prefer the explicit MLX directory. A directory named only
        # ``Qwen3-ASR-0.6B`` may contain the official PyTorch checkpoint,
        # which has a different weight layout and cannot be loaded by MLX.
        for dirname in (f"{QWEN3_MODEL_NAME}-MLX", QWEN3_MODEL_NAME):
            candidate = Path(models_dir).expanduser() / dirname
            if candidate.exists():
                return str(candidate)
    # Only select the Hugging Face model when it is already cached. Auto mode
    # must not trigger a multi-GB model download after the user removed it.
    try:
        from huggingface_hub import scan_cache_dir

        cached_repos = {repo.repo_id for repo in scan_cache_dir().repos}
        if QWEN3_MLX_MODEL_ID in cached_repos:
            repo = next(
                repo
                for repo in scan_cache_dir().repos
                if repo.repo_id == QWEN3_MLX_MODEL_ID
            )
            revisions = sorted(
                repo.revisions,
                key=lambda revision: revision.last_modified,
                reverse=True,
            )
            if revisions:
                return str(revisions[0].snapshot_path)
    except ImportError:
        pass
    except Exception as exc:
        print(f"  Warning: unable to inspect Hugging Face cache: {exc}")
    return None


def find_whisper_model(model_name: str) -> str | None:
    """Find whisper model file in known locations."""
    filename = f"ggml-{model_name}.bin"
    for search_path in MODEL_SEARCH_PATHS:
        model_path = search_path / filename
        if model_path.exists():
            return str(model_path)
    return None


def resolve_engine() -> str:
    """Determine which engine to use: 'qwen3' if available, else 'whisper'."""
    if find_qwen3_model():
        return "qwen3"
    return "whisper"


DEFAULT_SEGMENT_SECONDS = 30
DEFAULT_COOLDOWN_SECONDS = 0.4


def _clear_mlx_cache() -> None:
    """Release MLX Metal cache between segments to avoid GPU memory buildup and UI lag."""
    try:
        import mlx.core as mx
    except ImportError:
        return
    try:
        if hasattr(mx, "clear_cache"):
            mx.clear_cache()
        elif hasattr(mx, "metal") and hasattr(mx.metal, "clear_cache"):
            mx.metal.clear_cache()
    except Exception:
        pass


def split_wav_segments(wav_path: str, segment_dir: str, segment_seconds: int = DEFAULT_SEGMENT_SECONDS) -> list[str]:
    """Split a WAV file into fixed-length 16kHz mono segments with ffmpeg."""
    if segment_seconds <= 0:
        return [wav_path]

    pattern = os.path.join(segment_dir, "seg_%03d.wav")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", wav_path,
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        "-f", "segment", "-segment_time", str(segment_seconds),
        "-y", pattern,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  Warning: ffmpeg segmentation failed, falling back to full audio: {result.stderr[:200]}")
        return [wav_path]

    segments = sorted(str(p) for p in Path(segment_dir).glob("seg_*.wav"))
    return segments or [wav_path]


def transcribe_audio_qwen3(
    audio_path: str,
    language: str | None = None,
    segment_seconds: int = DEFAULT_SEGMENT_SECONDS,
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
) -> str | None:
    """Transcribe audio using Qwen3-ASR in short segments with Metal cache clearing and cooldown."""
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    model_path = find_qwen3_model()
    if not model_path:
        return None

    max_tokens = max(384, int(max(segment_seconds, 30) * 13))

    try:
        from qwen3_asr_mlx import Qwen3ASR
        print(f"  Transcribing with Qwen3-ASR ({model_path})...", flush=True)
        model = Qwen3ASR.from_pretrained(model_path)
        with tempfile.TemporaryDirectory() as seg_dir:
            segments = split_wav_segments(audio_path, seg_dir, segment_seconds)
            if len(segments) > 1:
                print(
                    f"  Segmented into {len(segments)} chunks ({segment_seconds}s each, "
                    f"cooldown {cooldown_seconds}s)...",
                    flush=True,
                )
            parts: list[str] = []
            for idx, seg_path in enumerate(segments, 1):
                t0 = time.time()
                result = model.transcribe(
                    seg_path,
                    language=language,
                    max_tokens=max_tokens,
                    chunk_duration=float(segment_seconds if segment_seconds > 0 else 30),
                )
                text = (result.text or "").strip()
                if text:
                    parts.append(text)
                if len(segments) > 1:
                    dt = time.time() - t0
                    print(f"    [{idx}/{len(segments)}] {Path(seg_path).name} ({dt:.1f}s)", flush=True)
                _clear_mlx_cache()
                if cooldown_seconds > 0 and idx < len(segments):
                    time.sleep(cooldown_seconds)
            return "\n\n".join(parts) if parts else None
    except ImportError:
        pass
    except Exception as exc:
        print(f"  Warning: qwen3-asr-mlx failed: {exc}")
        return None

    try:
        from mlx_audio.stt.utils import load_model
    except ImportError:
        print("  Warning: mlx_audio not installed, falling back to whisper")
        return None

    lang = language or "zh"
    print(f"  Transcribing with Qwen3-ASR ({QWEN3_MODEL_NAME})...", flush=True)
    model = load_model(model_path)
    with tempfile.TemporaryDirectory() as seg_dir:
        segments = split_wav_segments(audio_path, seg_dir, segment_seconds)
        parts = []
        for idx, seg_path in enumerate(segments, 1):
            t0 = time.time()
            result = model.generate(seg_path, language=lang)
            text = (result.text or "").strip()
            if text:
                parts.append(text)
            if len(segments) > 1:
                dt = time.time() - t0
                print(f"    [{idx}/{len(segments)}] {Path(seg_path).name} ({dt:.1f}s)", flush=True)
            _clear_mlx_cache()
            if cooldown_seconds > 0 and idx < len(segments):
                time.sleep(cooldown_seconds)
        return "\n\n".join(parts) if parts else None


def sanitize_filename(name: str, max_len: int = 50) -> str:
    """Create a safe filename from a string."""
    safe = re.sub(r'[^\w\s-]', '', name)
    safe = re.sub(r'[\s-]+', '-', safe).strip('-')
    return safe[:max_len]


def convert_to_wav(audio_path: str, wav_path: str) -> bool:
    """Convert audio file to 16kHz mono WAV using ffmpeg."""
    cmd = [
        "ffmpeg", "-i", audio_path,
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        "-y", wav_path
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return result.returncode == 0


def transcribe_audio_whisper(wav_path: str, model_name: str, language: str | None = None) -> str | None:
    """Run whisper-cli on a WAV file and return transcript text."""
    model_path = find_whisper_model(model_name)
    if not model_path:
        print(f"Error: Model ggml-{model_name}.bin not found.")
        print(f"Download it: curl -L -o ~/Models/whisper-cpp/ggml-{model_name}.bin "
              f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{model_name}.bin")
        return None

    cmd = [WHISPER_CLI, "-m", model_path, "-f", wav_path, "--no-timestamps"]
    if language:
        cmd.extend(["-l", language])

    print(f"  Transcribing with whisper-cpp ({model_name} model)...")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)

    if result.returncode != 0:
        print(f"  Error: whisper-cli failed: {result.stderr[:500]}")
        return None

    lines = []
    for line in result.stdout.strip().split('\n'):
        line = line.strip()
        if line and not line.startswith('['):
            lines.append(line)

    return '\n\n'.join(lines) if lines else result.stdout.strip()


def transcribe_audio(
    audio_path: str,
    engine: str,
    model_name: str,
    language: str | None = None,
    segment_seconds: int = DEFAULT_SEGMENT_SECONDS,
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
) -> str | None:
    """Transcribe audio with the selected engine (qwen3 or whisper)."""
    if engine == "qwen3":
        result = transcribe_audio_qwen3(
            audio_path,
            language,
            segment_seconds=segment_seconds,
            cooldown_seconds=cooldown_seconds,
        )
        if result:
            return result
        print("  Qwen3-ASR failed, falling back to whisper...")
        engine = "whisper"

    return transcribe_audio_whisper(audio_path, model_name, language)


def format_transcript(text: str) -> str:
    """Format raw transcript into readable paragraphs."""
    # Split into sentences and group ~3 per paragraph
    sentences = re.split(r'(?<=[.!?])\s+', text)
    paragraphs = []
    for i in range(0, len(sentences), 3):
        paragraph = ' '.join(sentences[i:i+3])
        if paragraph.strip():
            paragraphs.append(paragraph.strip())
    return '\n\n'.join(paragraphs)


def generate_id() -> str:
    """Generate a podcast episode ID."""
    date_str = datetime.now().strftime('%Y%m%d')
    # Find existing IDs for today
    existing = set()
    if SOURCES_JSONL.exists():
        with open(SOURCES_JSONL, 'r') as f:
            for line in f:
                line = line.strip()
                if line:
                    entry = json.loads(line)
                    if entry['id'].startswith(f'pod-{date_str}'):
                        existing.add(entry['id'])
    seq = 1
    while f'pod-{date_str}-{seq:03d}' in existing:
        seq += 1
    return f'pod-{date_str}-{seq:03d}'


def save_transcript_md(transcript: str, episode_data: dict, engine: str, model_name: str,
                       output_dir: Path, show: str = 'Unknown',
                       language: str = 'auto', description: str = '') -> Path:
    """Save transcript as markdown file.

    show/language/description are processing-time metadata written into the .md
    header but NOT stored in sources.jsonl.
    """
    output_dir.mkdir(parents=True, exist_ok=True)

    safe_show = sanitize_filename(show)
    safe_title = sanitize_filename(episode_data.get('title', 'Untitled'))
    episode_id = episode_data['id']
    filename = f"{safe_show}_{safe_title}_{episode_id}.md"
    output_path = output_dir / filename

    formatted = format_transcript(transcript)

    model_label = QWEN3_MODEL_NAME if engine == "qwen3" else f"whisper-{model_name}"

    content = f"# {episode_data.get('title', 'Untitled')}\n\n"
    content += f"**Show:** {show}\n"
    content += f"**Date:** {datetime.now().strftime('%Y-%m-%d')}\n"
    if episode_data.get('source'):
        content += f"**Source:** [{episode_data['source']}]({episode_data['source']})\n"
    content += f"**Language:** {language}\n"
    content += f"**Model:** {model_label}\n\n"
    if description:
        content += f"## Description\n\n{description}\n\n"
    content += f"## Transcript\n\n{formatted}\n"

    output_path.write_text(content, encoding='utf-8')
    return output_path


def append_jsonl(episode_data: dict):
    """Append episode metadata to sources.jsonl."""
    with open(SOURCES_JSONL, 'a') as f:
        f.write(json.dumps(episode_data, ensure_ascii=False) + '\n')


def transcribe_from_rss(rss_url: str, count: int, engine: str, model: str,
                        language: str | None, output_dir: Path,
                        segment_seconds: int = DEFAULT_SEGMENT_SECONDS,
                        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS):
    """Download and transcribe episodes from RSS feed."""
    try:
        import feedparser
    except ImportError:
        print("Error: feedparser not installed. Run: pip install feedparser")
        sys.exit(1)

    try:
        import requests
    except ImportError:
        print("Error: requests not installed. Run: pip install requests")
        sys.exit(1)

    print(f"Fetching RSS feed: {rss_url}")
    feed = feedparser.parse(rss_url)

    if not feed.entries:
        print("Error: No episodes found in RSS feed.")
        return

    show_name = feed.feed.get('title', 'Unknown Show')
    print(f"Show: {show_name}")
    print(f"Episodes available: {len(feed.entries)}")
    print(f"Transcribing latest {count} episode(s) [engine: {engine}]...\n")

    for i, entry in enumerate(feed.entries[:count]):
        title = entry.get('title', f'Episode {i+1}')
        description = entry.get('summary', '')
        link = entry.get('link', '')
        published = entry.get('published', '')

        # Find audio URL from enclosures
        audio_url = None
        for enclosure in entry.get('enclosures', []):
            if 'audio' in enclosure.get('type', ''):
                audio_url = enclosure.get('href')
                break

        # Fallback: check links
        if not audio_url:
            for link_entry in entry.get('links', []):
                if 'audio' in link_entry.get('type', ''):
                    audio_url = link_entry.get('href')
                    break

        if not audio_url:
            print(f"  [{i+1}/{count}] Skipping '{title}' - no audio URL found")
            continue

        print(f"  [{i+1}/{count}] {title}")
        print(f"  Audio: {audio_url[:80]}...")

        episode_id = generate_id()

        # Download audio to temp file
        with tempfile.TemporaryDirectory() as tmpdir:
            ext = Path(audio_url.split('?')[0]).suffix or '.mp3'
            audio_path = os.path.join(tmpdir, f"episode{ext}")
            wav_path = os.path.join(tmpdir, "episode.wav")

            print(f"  Downloading audio...")
            response = requests.get(audio_url, stream=True, timeout=60)
            response.raise_for_status()
            with open(audio_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)

            print(f"  Converting to WAV (16kHz mono)...")
            if not convert_to_wav(audio_path, wav_path):
                print(f"  Error: ffmpeg conversion failed")
                continue

            transcript = transcribe_audio(
                wav_path, engine, model, language,
                segment_seconds=segment_seconds,
                cooldown_seconds=cooldown_seconds,
            )
            if not transcript:
                continue

        # Save results
        episode_data = {
            'id': episode_id,
            'type': 'podcast',
            'source': link,
            'title': title,
            'tags': [],
            'added_at': datetime.now().strftime('%Y-%m-%d'),
            'output': '',
        }

        output_path = save_transcript_md(
            transcript, episode_data, engine, model, output_dir=output_dir,
            show=show_name, language=language or 'auto', description=description)
        episode_data['output'] = str(output_path.relative_to(PROJECT_ROOT))
        append_jsonl(episode_data)

        print(f"  Saved: {output_path.relative_to(PROJECT_ROOT)}")
        print()

    print("Done!")


def transcribe_from_file(audio_path: str, title: str, show: str, engine: str, model: str,
                         language: str | None, url: str | None, tags: list[str],
                         output_dir: Path,
                         segment_seconds: int = DEFAULT_SEGMENT_SECONDS,
                         cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS):
    """Transcribe a local audio file."""
    audio_path = Path(audio_path).resolve()
    if not audio_path.exists():
        print(f"Error: Audio file not found: {audio_path}")
        sys.exit(1)

    print(f"Transcribing: {audio_path.name}")
    episode_id = generate_id()

    with tempfile.TemporaryDirectory() as tmpdir:
        wav_path = os.path.join(tmpdir, "episode.wav")

        print(f"  Converting to WAV (16kHz mono)...")
        if not convert_to_wav(str(audio_path), wav_path):
            print("  Error: ffmpeg conversion failed")
            sys.exit(1)

        transcript = transcribe_audio(
            wav_path, engine, model, language,
            segment_seconds=segment_seconds,
            cooldown_seconds=cooldown_seconds,
        )
        if not transcript:
            sys.exit(1)

    episode_data = {
        'id': episode_id,
        'type': 'podcast',
        'source': url or '',
        'title': title,
        'tags': tags,
        'added_at': datetime.now().strftime('%Y-%m-%d'),
        'output': '',
    }

    output_path = save_transcript_md(
        transcript, episode_data, engine, model, output_dir=output_dir,
        show=show, language=language or 'auto')
    episode_data['output'] = str(output_path.relative_to(PROJECT_ROOT))
    append_jsonl(episode_data)

    print(f"  Saved: {output_path.relative_to(PROJECT_ROOT)}")
    print("Done!")


def main():
    parser = argparse.ArgumentParser(description='Transcribe audio/video (Qwen3-ASR default, whisper fallback)')

    # Input source (mutually exclusive)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--rss', help='RSS feed URL to download and transcribe episodes')
    source.add_argument('--audio', help='Path to local audio or video file (ffmpeg extracts audio automatically)')

    # RSS options
    parser.add_argument('--count', type=int, default=1, help='Number of episodes to transcribe from RSS (default: 1)')

    # Audio file options
    parser.add_argument('--title', default='Untitled Episode', help='Episode title (for local audio)')
    parser.add_argument('--show', default='Unknown Show', help='Show name (for local audio)')
    parser.add_argument('--url', help='Source URL (optional, for local audio)')
    parser.add_argument('--tags', default='', help='Comma-separated tags')

    # Output options
    parser.add_argument('--output-dir', required=True,
                        help='Directory to save transcript files (e.g., investment/洪灏/)')

    # Engine options
    parser.add_argument('--engine', choices=['auto', 'qwen3', 'whisper'], default='auto',
                        help='Transcription engine (default: auto = qwen3 if available, else whisper)')
    parser.add_argument('--model', default='base', choices=['tiny', 'base', 'small', 'medium', 'large'],
                        help='Whisper model size, only used when engine=whisper (default: base)')
    parser.add_argument('--language', '-l', help='Language code (e.g., en, zh, ja). Auto-detect if not specified.')
    parser.add_argument('--segment-seconds', type=int, default=DEFAULT_SEGMENT_SECONDS,
                        help=f'Split WAV into N-second chunks for Qwen3-ASR to avoid UI lag (default: {DEFAULT_SEGMENT_SECONDS}; 0 to disable)')
    parser.add_argument('--cooldown-seconds', type=float, default=DEFAULT_COOLDOWN_SECONDS,
                        help=f'Pause seconds between Qwen3-ASR chunks after clearing Metal cache (default: {DEFAULT_COOLDOWN_SECONDS})')

    args = parser.parse_args()

    # Resolve output dir relative to project root
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir

    # Resolve engine
    engine = args.engine if args.engine != 'auto' else resolve_engine()

    # Verify ffmpeg is available
    if not shutil.which("ffmpeg"):
        print("Error: ffmpeg not found. Install with: brew install ffmpeg")
        sys.exit(1)

    # Verify whisper-cli if needed
    if engine == "whisper" and not shutil.which("whisper-cli"):
        print("Error: whisper-cli not found. Install with: brew install whisper-cpp")
        sys.exit(1)

    tags = [t.strip() for t in args.tags.split(',') if t.strip()] if args.tags else []

    if args.rss:
        transcribe_from_rss(
            args.rss, args.count, engine, args.model, args.language, output_dir,
            segment_seconds=args.segment_seconds,
            cooldown_seconds=args.cooldown_seconds,
        )
    else:
        transcribe_from_file(
            args.audio, args.title, args.show, engine, args.model,
            args.language, args.url, tags, output_dir,
            segment_seconds=args.segment_seconds,
            cooldown_seconds=args.cooldown_seconds,
        )


if __name__ == '__main__':
    main()
