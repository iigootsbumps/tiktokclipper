#!/usr/bin/env python3
"""
clipper.py - turn a long video into vertical (9:16) clips with burned-in,
word-highlighted captions. Free: local Whisper + FFmpeg.

Usage:
  python clipper.py "https://youtube.com/watch?v=XXXX" -n 8
  python clipper.py my_video.mp4 -n 5 --picker ollama --layout blur
"""
import argparse, json, os, re, subprocess, sys, time, urllib.request
from pathlib import Path

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # hide console flashes on Windows
APP_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
os.environ["PATH"] = str(APP_DIR) + os.pathsep + os.environ.get("PATH", "")  # use bundled ffmpeg.exe

HOOK_WORDS = {
    "secret", "never", "always", "mistake", "biggest", "worst", "best", "crazy",
    "insane", "truth", "nobody", "everyone", "why", "how", "stop", "wrong",
    "actually", "honestly", "literally", "money", "free", "hack", "lesson",
    "believe", "shocking", "problem", "learned", "changed", "story",
}


# ----------------------------------------------------------------- download
def slugify(t):
    t = re.sub(r"[^\w\- ]+", "", t, flags=re.UNICODE).strip()
    return t[:60].strip() or "video"


def resolve_source(source, out):
    """Return (project_dir, local_video_or_None, title)."""
    if os.path.isfile(source):
        title = Path(source).stem
        return Path(out) / slugify(title), Path(source), title
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
        info = ydl.extract_info(source, download=False)
    title = info.get("title") or "video"
    return Path(out) / slugify(title), None, title


def download(source, dest: Path) -> Path:
    if dest.exists():
        return dest
    print("Downloading video...")
    import yt_dlp
    opts = {"format": "bv*[height<=1080]+ba/b[height<=1080]/b", "merge_output_format": "mp4",
            "outtmpl": str(dest), "quiet": True, "no_warnings": True, "noprogress": True,
            "noplaylist": True, "ffmpeg_location": str(APP_DIR)}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([source])
    return dest


def clean_title(t):
    t = re.sub(r"^(?:(?:so|and|but|um+|uh+|okay|ok|well|like|yeah)[,\s]+)+", "", t.strip(), flags=re.I)
    t = t.rstrip(" .,!;:")
    if len(t) > 60:
        t = t[:60].rsplit(" ", 1)[0] + "\u2026"
    return t[:1].upper() + t[1:]


def make_thumb(src, t, dest, height):
    subprocess.run(["ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                    "-vf", f"scale=-2:{height}", str(dest)],
                   creationflags=NOWIN, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------- transcribe
def transcribe(video: Path, workdir: Path, model_size: str, language=None):
    cache = workdir / f"transcript_{model_size}_{language or 'auto'}.json"
    if cache.exists():
        print("Using cached transcript.")
        return json.loads(cache.read_text())
    from faster_whisper import WhisperModel
    print(f"Transcribing with Whisper '{model_size}', language={language or 'auto'} "
          "(first run downloads the model)...")
    model = WhisperModel(model_size, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    segments, info = model.transcribe(
        str(video), language=language, word_timestamps=True, vad_filter=True,
        beam_size=1, condition_on_previous_text=False,
    )
    print(f"Detected language: {info.language} ({info.language_probability:.0%})")
    words, last_pct = [], -1
    for seg in segments:
        for w in seg.words or []:
            words.append({"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)})
        pct = int(100 * seg.end / info.duration) if info.duration else 0
        if pct // 5 > last_pct // 5:
            print(f"  transcribing... {pct}%")
            last_pct = pct
    cache.write_text(json.dumps(words))
    return words


def to_sentences(words):
    """Group words into sentences using end punctuation or long pauses."""
    sents, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        gap = (words[i + 1]["s"] - w["e"]) if i + 1 < len(words) else 99
        if re.search(r"[.!?]$", w["w"]) or gap > 1.0:
            sents.append(cur)
            cur = []
    if cur:
        sents.append(cur)
    return [{"s": s[0]["s"], "e": s[-1]["e"], "text": " ".join(x["w"] for x in s)} for s in sents]


# ------------------------------------------------------------------ pickers
def heuristic_pick(sents, n, min_len, max_len):
    cands = []
    for i in range(len(sents)):
        j = i
        while j < len(sents) and sents[j]["e"] - sents[i]["s"] < min_len:
            j += 1
        if j >= len(sents):
            break
        # allow a few lengths up to max_len
        for k in range(j, min(j + 6, len(sents))):
            dur = sents[k]["e"] - sents[i]["s"]
            if dur > max_len:
                break
            text = " ".join(x["text"] for x in sents[i:k + 1])
            toks = re.findall(r"[a-zA-Z']+", text.lower())
            if not toks:
                continue
            wps = len(toks) / dur
            score = 0.0
            score += min(wps, 3.5)                                  # energetic speech
            score += 0.6 * text.count("?") + 0.4 * text.count("!")
            score += 0.5 * sum(t in HOOK_WORDS for t in toks[:25])  # hook in the opening
            score += 0.15 * sum(t in HOOK_WORDS for t in toks)
            first = sents[i]["text"]
            if first.endswith("?") or re.match(r"(?i)^(so|what|here's|the|why|how|if|stop|never)\b", first):
                score += 1.0
            if re.search(r"[.!?]$", sents[k]["text"]):
                score += 0.5                                         # clean ending
            cands.append({"start": sents[i]["s"], "end": sents[k]["e"], "score": score,
                          "title": clean_title(first)})
    return top_non_overlapping(cands, n)


def top_non_overlapping(cands, n):
    chosen = []
    for c in sorted(cands, key=lambda c: -c["score"]):
        if all(c["end"] <= x["start"] or c["start"] >= x["end"] for x in chosen):
            chosen.append(c)
        if len(chosen) == n:
            break
    return sorted(chosen, key=lambda c: c["start"])


def llm_prompt(chunk_text, min_len, max_len):
    return (
        "You are an expert short-form video editor. Below is a transcript with "
        "[start_seconds] before each sentence. Pick up to 3 moments that would work as "
        f"TikTok clips: {min_len}-{max_len} seconds long, strong hook in the first sentence, "
        "one self-contained idea, satisfying ending. Reply with ONLY a JSON array like "
        '[{"start": 12.3, "end": 58.0, "score": 8, "title": "short title"}]. '
        "Use start/end values taken from the sentence timestamps. score is 1-10.\n\n"
        + chunk_text
    )


def call_llm(picker, prompt, model):
    if picker == "ollama":
        req = urllib.request.Request(
            "http://localhost:11434/api/generate",
            data=json.dumps({"model": model, "prompt": prompt, "stream": False}).encode(),
            headers={"Content-Type": "application/json"},
        )
        return json.loads(urllib.request.urlopen(req, timeout=600).read())["response"]
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("The 'anthropic' picker needs a paid API key. Choose 'heuristic' (free) or 'ollama' instead.")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({"model": model, "max_tokens": 1500,
                         "messages": [{"role": "user", "content": prompt}]}).encode(),
        headers={"Content-Type": "application/json",
                 "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"},
    )
    return json.loads(urllib.request.urlopen(req, timeout=120).read())["content"][0]["text"]


def llm_pick(sents, n, min_len, max_len, picker, model):
    chunks, cur, start = [], [], sents[0]["s"]
    for s in sents:
        if s["s"] - start > 600 and cur:  # ~10 minute chunks
            chunks.append(cur)
            cur, start = [], s["s"]
        cur.append(s)
    chunks.append(cur)

    starts = [s["s"] for s in sents]
    ends = [s["e"] for s in sents]
    cands = []
    for idx, ch in enumerate(chunks, 1):
        print(f"Asking {picker} about chunk {idx}/{len(chunks)}...")
        text = "\n".join(f"[{s['s']:.1f}] {s['text']}" for s in ch)
        try:
            raw = call_llm(picker, llm_prompt(text, min_len, max_len), model)
            items = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
        except Exception as ex:
            print(f"  skipped chunk ({ex})")
            continue
        for it in items:
            try:
                st = min(starts, key=lambda x: abs(x - float(it["start"])))
                en = min(ends, key=lambda x: abs(x - float(it["end"])))
                if min_len * 0.7 <= en - st <= max_len * 1.3:
                    cands.append({"start": st, "end": en, "score": float(it.get("score", 5)),
                                  "title": clean_title(str(it.get("title", "")))})
            except Exception:
                continue
    return top_non_overlapping(cands, n)


# ----------------------------------------------------------------- captions
def ass_time(t):
    cs = int(round(t * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def build_ass(words, clip_start, clip_end, path, font="Arial", size=84):
    ws = [{"w": w["w"], "s": w["s"] - clip_start, "e": w["e"] - clip_start}
          for w in words if w["s"] >= clip_start and w["e"] <= clip_end]
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n"
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,"
        "Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Default,{font},{size},&H0000F0FF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,"
        "100,100,0,0,1,7,2,2,80,80,520,1\n\n"
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )
    lines, i = [], 0
    while i < len(ws):
        grp = ws[i:i + 3]
        i += 3
        end = ws[i]["s"] if i < len(ws) and ws[i]["s"] - grp[-1]["e"] < 0.4 else grp[-1]["e"] + 0.1
        text = ""
        for k, w in enumerate(grp):
            nxt = grp[k + 1]["s"] if k + 1 < len(grp) else end
            text += f"{{\\k{max(1, int((nxt - w['s']) * 100))}}}{w['w'].upper()} "
        lines.append(f"Dialogue: 0,{ass_time(grp[0]['s'])},{ass_time(end)},Default,,0,0,0,,{text.strip()}")
    Path(path).write_text(header + "\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------------- cut
def render_clip(video, words, clip, out_path, layout):
    outdir = Path(out_path).parent
    ass_name = Path(out_path).stem + ".ass"
    build_ass(words, clip["start"], clip["end"], outdir / ass_name)
    if layout == "blur":
        vf = ("[0:v]split[a][b];"
              "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=30:5[bg];"
              "[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,"
              f"subtitles={ass_name}[v]")
    else:  # centre crop
        vf = (f"[0:v]crop='min(iw,ih*9/16)':'min(ih,iw*16/9)',scale=1080:1920,"
              f"subtitles={ass_name}[v]")
    cmd = ["ffmpeg", "-y", "-ss", f"{clip['start']:.2f}", "-i", str(Path(video).resolve()),
           "-t", f"{clip['end'] - clip['start']:.2f}", "-filter_complex", vf,
           "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", Path(out_path).name]
    subprocess.run(cmd, check=True, cwd=outdir, creationflags=NOWIN,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (outdir / ass_name).unlink(missing_ok=True)


def process(source, num=6, min_len=30, max_len=75, picker="heuristic", llm_model=None,
            whisper="small", layout="crop", out="clips", language="en"):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    print("Looking up video...")
    project, local, title = resolve_source(source, out)
    work = project / "_work"
    work.mkdir(parents=True, exist_ok=True)
    video = local or download(source, work / "source.mp4")
    lang = None if language in (None, "", "auto") else language
    words = transcribe(video, work, whisper, lang)
    if not words:
        raise RuntimeError("No speech found in the video.")
    sents = to_sentences(words)

    if picker == "heuristic":
        clips = heuristic_pick(sents, num, min_len, max_len)
    else:
        model = llm_model or ("llama3.1:8b" if picker == "ollama" else "claude-sonnet-4-6")
        clips = llm_pick(sents, num, min_len, max_len, picker, model)
        if not clips:
            print("LLM returned nothing usable, falling back to heuristic picker.")
            clips = heuristic_pick(sents, num, min_len, max_len)

    for f in project.glob("clip_*"):
        f.unlink()
    src_thumb = project / "source_thumb.png"
    make_thumb(video, max(1.0, words[-1]["e"] * 0.1), src_thumb, 56)
    entry = {"title": title, "video": str(video), "thumb": str(src_thumb),
             "folder": str(project), "created": time.strftime("%b %d"), "clips": []}

    print(f"\nRendering {len(clips)} clips...")
    for i, c in enumerate(clips, 1):
        name = f"clip_{i:02d}_{int(c['start'])}s.mp4"
        print(f"  [{i}/{len(clips)}] {name}  ({c['end'] - c['start']:.0f}s)  {c['title']}")
        render_clip(video, words, c, project / name, layout)
        stem = Path(name).stem
        make_thumb(project / name, 1.0, project / f"{stem}_s.png", 56)
        make_thumb(project / name, 1.0, project / f"{stem}_l.png", 320)
        entry["clips"].append({"file": str(project / name), "title": c["title"],
                               "start": c["start"], "end": c["end"],
                               "thumb": str(project / f"{stem}_s.png"),
                               "thumb_large": str(project / f"{stem}_l.png")})
    print(f"\nDone. {len(clips)} clips saved in: {project}")
    return entry


def main():
    ap = argparse.ArgumentParser(description="Long video -> vertical TikTok clips")
    ap.add_argument("source", help="YouTube URL or local video file")
    ap.add_argument("-n", "--num", type=int, default=6, help="number of clips")
    ap.add_argument("--min", type=int, default=30, help="min clip seconds")
    ap.add_argument("--max", type=int, default=75, help="max clip seconds")
    ap.add_argument("--picker", choices=["heuristic", "ollama", "anthropic"], default="heuristic")
    ap.add_argument("--llm-model", default=None, help="model name for ollama/anthropic")
    ap.add_argument("--whisper", default="small", help="tiny/base/small/medium/large-v3")
    ap.add_argument("--layout", choices=["crop", "blur"], default="crop")
    ap.add_argument("--language", default="en", help="spoken language code (en, nl, es...) or 'auto'")
    ap.add_argument("--out", default="clips", help="output folder")
    a = ap.parse_args()
    process(a.source, a.num, a.min, a.max, a.picker, a.llm_model, a.whisper, a.layout, a.out, a.language)


if __name__ == "__main__":
    main()
