"""FastAPI 서버 테스트 (TestClient, 렌더는 하지 않음)."""
from pathlib import Path

import pytest

from app.catalog import Catalog
from app.config import load_settings
from app.server import create_app


@pytest.fixture()
def client(tmp_path):
    from fastapi.testclient import TestClient

    settings = load_settings(
        memes_dir=tmp_path / "memes",
        sfx_dir=tmp_path / "sfx",
        bgm_dir=tmp_path / "bgm",
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
    ).copy(provider="demo", api_key="", tts_engine="silent", ranks=3)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_index_page(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "랭킹 쇼츠 자동 편집기" in response.text
    assert "영상 생성" in response.text


def test_healthz(client):
    assert client.get("/healthz").json()["ok"] is True


def test_status_includes_catalog(client):
    data = client.get("/api/status").json()
    assert data["catalog"]["memes"] >= 5
    assert data["catalog"]["sfx"] >= 3
    assert "voices" in data
    assert data["size"] == "1080x1920"


def test_plan_endpoint(client):
    response = client.post("/api/plan", data={
        "topic": "편의점 신상 과자",
        "guidelines": "반말, 빠른 템포",
        "ranks": 4,
        "provider": "demo",
    })
    assert response.status_code == 200
    data = response.json()
    assert data["title"]
    assert len([s for s in data["segments"] if s["kind"] == "item"]) == 4
    assert data["total_duration"] > 0
    assert data["source"] == "demo"


def test_plan_requires_topic(client):
    response = client.post("/api/plan", data={"topic": "  "})
    assert response.status_code == 400


def test_upload_and_delete_meme(client, tmp_path):
    from PIL import Image

    sample = tmp_path / "샘플.png"
    Image.new("RGB", (32, 32), (200, 40, 40)).save(sample)

    with open(sample, "rb") as handle:
        response = client.post(
            "/api/library/upload",
            data={"kind": "memes", "tags": "테스트, 밈"},
            files=[("files", ("새밈.png", handle, "image/png"))],
        )
    assert response.status_code == 200, response.text
    saved = response.json()["saved"]
    assert saved == ["새밈.png"]

    stats = client.get("/api/library").json()
    assert "새밈.png" in [item["name"] for item in stats["meme_files"]]
    entry = next(item for item in stats["meme_files"] if item["name"] == "새밈.png")
    assert "테스트" in entry["tags"]

    deleted = client.delete("/api/library/memes/새밈.png")
    assert deleted.status_code == 200
    assert "새밈.png" not in [item["name"] for item in deleted.json()["catalog"]["meme_files"]]


def test_upload_rejects_wrong_type(client):
    response = client.post(
        "/api/library/upload",
        data={"kind": "memes"},
        files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))],
    )
    assert response.status_code == 400


def test_media_serves_meme(client):
    response = client.get("/files/memes/shock.png")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/")


def test_jobs_empty(client):
    assert client.get("/api/jobs").json() == []


def test_job_not_found(client):
    assert client.get("/api/jobs/nope").status_code == 404
