"""Bedöm samma fynd som kvällsrapporten och mejla enbart nya notifieringar."""
import argparse
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from history.analysis import spara_marknadsvardesobservation
from history.find_feedback import spara_fyndfeedback
from history.state import ladda_state, spara_state, redan_notifierad, markera_notifierad
from pipeline.candidates import _skicka_kandidat
from reporting import daily_market_report as reports


def collection_day(path: Path) -> str:
    data = json.loads(path.read_text())
    stamp = datetime.fromisoformat(data["observed_at"])
    if stamp.utcoffset() is None or data.get("ads", 0) <= 0:
        raise ValueError("Insamlingen saknar giltig observationstid eller annonser.")
    day = stamp.astimezone(ZoneInfo("Europe/Stockholm")).date().isoformat()
    if data.get("date") != day:
        raise ValueError("Insamlingens datum stämmer inte med observationstiden.")
    return day


def run(day: str, *, no_email: bool = False) -> dict:
    # Rapportens fullständiga urval är enda källan för notifieringsbeslutet.
    # Ingen andra värdering eller separat score-/marginalgräns får införas här.
    findings = reports._fynd(day, include_details=True)
    state = ladda_state()
    stats = {"date": day, "findings": len(findings), "already_notified": 0,
             "eligible_notifications": 0, "emails_sent": 0, "email_disabled": no_email}
    try:
        for finding in findings:
            car = dict(finding["car"])
            car["urls"] = car.get("urls") or ([car["url"]] if car.get("url") else [])
            value, score = finding["valuation"], finding["score"]
            spara_marknadsvardesobservation(car, value, score=score)
            spara_fyndfeedback(car, value, score)
            if redan_notifierad(car, state):
                stats["already_notified"] += 1
                print(f"REDAN NOTIFIERAD: {car['vehicle_id']} | score {score} | {car.get('url')}", flush=True)
                continue
            stats["eligible_notifications"] += 1
            print(f"NY NOTIFIERING: {car['vehicle_id']} | score {score} | {car.get('url')}", flush=True)
            if no_email:
                continue
            if not _skicka_kandidat(car, value, score):
                raise RuntimeError(f"Fyndmejlet kunde inte skickas: {car['vehicle_id']}")
            markera_notifierad(car, state)
            spara_state(state)
            stats["emails_sent"] += 1
    finally:
        if not no_email:
            spara_state(state)
        print("Gemensam fyndbedömning: " + json.dumps(stats, ensure_ascii=False), flush=True)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--collection-status", required=True, type=Path)
    parser.add_argument("--no-email", action="store_true")
    args = parser.parse_args()
    run(collection_day(args.collection_status), no_email=args.no_email)
