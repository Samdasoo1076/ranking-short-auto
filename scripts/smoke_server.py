"""서버 스모크 테스트: 실제 uvicorn 을 띄우고 HTTP 로 전 과정을 확인한다.

    python scripts/smoke_server.py

기본값은 빠른 검증을 위해 360x640 / 12fps / 무음 TTS 를 쓴다.
실제 음성까지 확인하려면 `--live-tts`.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def wait_health(client: httpx.Client, timeout: float = 40.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = client.get("/healthz")
            if response.status_code == 200:
                return response.json()
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("서버가 뜨지 않았습니다")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--live-tts", action="store_true")
    parser.add_argument("--ranks", type=int, default=3)
    args = parser.parse_args()

    env = dict(os.environ)
    env.update({
        "VIDEO_WIDTH": "360",
        "VIDEO_HEIGHT": "640",
        "VIDEO_FPS": "12",
        "VIDEO_PRESET": "ultrafast",
        "VIDEO_CRF": "30",
        "TTS_ENGINE": "edge" if args.live_tts else "silent",
        "RANKS": str(args.ranks),
        "OUTPUT_DIR": str(ROOT / "output"),
        "CACHE_DIR": str(ROOT / "cache"),
    })
    log_path = ROOT / "cache" / "smoke-uvicorn.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.server:app", "--host", "127.0.0.1",
         "--port", str(args.port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=log_file, stderr=log_file,
    )
    base = f"http://127.0.0.1:{args.port}"
    failures: list[str] = []
    try:
        with httpx.Client(base_url=base, timeout=180) as client:
            print("health:", wait_health(client))
            page = client.get("/")
            print("GET /:", page.status_code, len(page.text), "bytes")
            status = client.get("/api/status").json()
            print("mode:", status["mode"], "| memes:", status["catalog"]["memes"], "| ffmpeg:", status["ffmpeg"])

            plan = client.post("/api/plan", data={
                "topic": "편의점 신상 과자", "guidelines": "반말, 템포 빠르게", "ranks": args.ranks,
                "provider": "demo",
            })
            print("POST /api/plan:", plan.status_code)
            if plan.status_code != 200:
                failures.append(f"plan {plan.status_code} {plan.text[:200]}")
            else:
                data = plan.json()
                print("  title:", data["title"], "| segments:", len(data["segments"]))

            # 업로드 → 카탈로그 반영 → 삭제
            from PIL import Image
            sample = ROOT / "cache" / "upload_test.png"
            Image.new("RGB", (48, 48), (40, 140, 210)).save(sample)
            with open(sample, "rb") as handle:
                up = client.post("/api/library/upload",
                                 data={"kind": "memes", "tags": "스모크,테스트"},
                                 files=[("files", ("upload_test.png", handle, "image/png"))])
            print("POST /api/library/upload:", up.status_code, up.json().get("saved"))
            if up.status_code != 200:
                failures.append(f"upload {up.status_code} {up.text[:200]}")
            delete = client.delete("/api/library/memes/upload_test.png")
            print("DELETE /api/library/memes/upload_test.png:", delete.status_code)

            # 실제 렌더 작업
            gen = client.post("/api/generate", data={
                "topic": "편의점 신상 과자", "guidelines": "반말, 템포 빠르게", "ranks": args.ranks,
                "provider": "demo",
            })
            print("POST /api/generate:", gen.status_code, gen.text[:200])
            if gen.status_code != 200:
                failures.append(f"generate {gen.status_code} {gen.text[:200]}")
            else:
                job_id = gen.json()["job_id"]
                deadline = time.time() + 600
                last = ""
                while time.time() < deadline:
                    job = client.get(f"/api/jobs/{job_id}").json()
                    stage = f"{job['progress'] * 100:5.1f}% {job['stage']}"
                    if stage != last:
                        print("  ", stage)
                        last = stage
                    if job["status"] in ("done", "error"):
                        break
                    time.sleep(1.5)
                print("job status:", job["status"], "| duration:", job["duration"], "| size(MB):", job["size_mb"])
                if job["status"] != "done":
                    failures.append(f"job {job['status']}: {job['error']}")
                else:
                    media = client.get(f"/media/{job_id}.mp4")
                    print("GET /media:", media.status_code, len(media.content), "bytes",
                          media.headers.get("content-type"))
                    if media.status_code != 200 or len(media.content) < 20_000:
                        failures.append("media download failed")
                    dl = client.get(f"/download/{job_id}")
                    print("GET /download:", dl.status_code, len(dl.content), "bytes",
                          dl.headers.get("content-disposition", "")[:60])
                    meta = client.get(f"/media/{job_id}.json")
                    print("GET timeline json:", meta.status_code)
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        log_file.close()

    if failures:
        print("\n실패:", *failures, sep="\n - ")
        print(f"\n서버 로그: {log_path}")
        return 1
    print("\n서버 스모크 테스트 통과")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
