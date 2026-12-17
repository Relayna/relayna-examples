"""Synthetic, read-only upstream for local tests and the offline Compose profile."""

from datetime import date

from fastapi import FastAPI, Query

app = FastAPI()


@app.get("/healthz")
def health():
    return {"status": "ready"}


@app.get("/search")
def search(
    q: str = Query(min_length=1, max_length=512),
    lang: str = "en",
    limit: int = Query(4, ge=1, le=10),
    since: date | None = None,
):
    entries = [
        ("adoption", "Demand", "The survey compares adoption across three provinces.", "2026-02-15"),
        ("adoption?utm_source=example", "Demand", "A syndicated copy of the survey.", "2026-02-15"),
        ("cost", "Costs", "The team measured equipment and maintenance costs.", "2025-06-09"),
        ("policy", "Policy", "The report compares local incentives for households.", "2026-01-20"),
        ("access", "Access", "The pilot focused on access outside major cities.", "2026-03-11"),
    ]
    items = [
        {
            "title": f"[Sample {lang}] {q} · {section}",
            "url": f"https://example.org/{path}",
            "snippet": f"{published} · {description}",
        }
        for path, section, description, published in entries
        if since is None or date.fromisoformat(published) >= since
    ]
    return {"items": items[:limit]}
