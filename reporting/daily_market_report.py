"""
Daglig marknadsrapport för Fiskabilar.

Rapporten och fyndmejlen använder samma fyndbedömning av den sparade
marknadshistoriken efter modellträningen.

Rapporten sammanfattar:
- nya annonser
- prisändringar
- försvunna annonser
- aktuella fynd
- marknadstrender
- Fiskabilar Analytics

Rapporten sparas alltid innan mejl försöks skickas.
Ett mejlfel får därför aldrig innebära att dagens rapport förloras.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

from app_logging.logger import always, error
from ml.calibration import required_margin, metadata as model_metadata, require_strict_finding_model
from valuation.market_value import _hamta_ml_borpris, berakna_fynd, _ar_leasingannons, MIN_KONTANTPRIS, bygg_marknadsunderlag
from config import MIN_MIL, MAX_MIL
from scoring.score import berakna_fyndscore
from notifications.sales_location import sales_location

from config import (
    DAILY_REPORT_KATALOG,
    FYND_TROSKEL,
    EPOST_TILL,
)

from history.analysis_storage import _las_observationer
from history.identity import canonical_vehicle_id
from history.find_feedback import HISTORIK_DIR as FEEDBACK_DIR
from history.analysis_trends import bygg_marknadstrender
from notifications.email import skicka_epost


TIDSZON = ZoneInfo("Europe/Stockholm")

WEBB_URL = os.getenv("FISKABILAR_WEBB_URL") or (
    "https://appsyndroms.github.io/"
    "Fiskabilar/#oversikt"
)


def _nu() -> datetime:
    return datetime.now(TIDSZON)


def _parse_tid(value: str | None) -> datetime | None:
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TIDSZON)

    return dt.astimezone(TIDSZON)


def _datum(post: dict) -> str | None:
    tid = _parse_tid(post.get("tid"))

    if not tid:
        return None

    return tid.date().isoformat()


def _kr(value) -> str:
    if not isinstance(value, (int, float)):
        return "?"

    return f"{value:,.0f}".replace(",", " ") + " kr"


def _diff(value) -> str:
    if not isinstance(value, (int, float)):
        return "?"

    return f"{value:+,.0f}".replace(",", " ") + " kr"


def _procent(value) -> str:
    if not isinstance(value, (int, float)):
        return "?"

    return f"{value:+.2f} %"


def _rubrik(post: dict) -> str:
    modell = str(
        post.get("modell") or ""
    ).strip()

    variant = str(
        post.get("variant") or ""
    ).strip()

    arsmodell = post.get(
        "arsmodell"
    )

    if variant and variant.lower() != modell.lower():
        return (
            f"{modell} "
            f"{variant} "
            f"{arsmodell}"
        ).strip()

    return (
        f"{modell} "
        f"{arsmodell}"
    ).strip()


def _annonsobservationer() -> list[dict]:
    return sorted(
        [
            post
            for post in _las_observationer()
            if post.get("typ") == "annons"
            and post.get("vehicle_id")
        ],
        key=lambda post:
        _parse_tid(
            post.get("tid")
        )
        or datetime.min.replace(
            tzinfo=TIDSZON
        ),
    )


def _varderingar() -> list[dict]:
    return sorted(
        [
            post
            for post in _las_observationer()
            if post.get("typ") == "marknadsvarde"
            and post.get("vehicle_id")
        ],
        key=lambda post:
        _parse_tid(
            post.get("tid")
        )
        or datetime.min.replace(
            tzinfo=TIDSZON
        ),
    )


def _senaste_per_dag_och_bil(
    observationer: list[dict],
) -> dict[tuple[str, str], dict]:

    resultat = {}

    for post in observationer:

        dag = _datum(post)
        vehicle_id = canonical_vehicle_id(post.get("vehicle_id"))

        if not dag or not vehicle_id:
            continue

        nyckel = (
            dag,
            str(vehicle_id),
        )

        tidigare = resultat.get(
            nyckel
        )

        if tidigare is None:
            resultat[nyckel] = post
            continue

        tidigare_tid = _parse_tid(
            tidigare.get("tid")
        )

        aktuell_tid = _parse_tid(
            post.get("tid")
        )

        if (
            aktuell_tid
            and (
                not tidigare_tid
                or aktuell_tid > tidigare_tid
            )
        ):
            resultat[nyckel] = post

    return resultat


def _forandringar(
    datum: str,
) -> dict:

    observationer = (
        _annonsobservationer()
    )

    dagliga = (
        _senaste_per_dag_och_bil(
            observationer
        )
    )

    idag = datetime.fromisoformat(
        datum
    ).date()

    igar = (
        idag
        - timedelta(days=1)
    ).isoformat()

    dagens = {
        vehicle_id: post
        for (
            dag,
            vehicle_id,
        ), post in dagliga.items()
        if dag == datum
    }

    gardagens = {
        vehicle_id: post
        for (
            dag,
            vehicle_id,
        ), post in dagliga.items()
        if dag == igar
    }

    forsta = {}

    for post in observationer:

        vehicle_id = str(
            post.get(
                "vehicle_id"
            )
        )

        dag = _datum(post)

        if not dag:
            continue

        if (
            vehicle_id not in forsta
            or dag
            < forsta[
                vehicle_id
            ][0]
        ):
            forsta[
                vehicle_id
            ] = (
                dag,
                post,
            )

    nya = [
        post
        for vehicle_id, post
        in dagens.items()
        if (
            forsta.get(
                vehicle_id,
                (None, None),
            )[0]
            == datum
        )
    ]

    prisandringar = []

    for (
        vehicle_id,
        aktuell,
    ) in dagens.items():

        tidigare = gardagens.get(
            vehicle_id
        )

        if not tidigare:
            continue

        gammalt = tidigare.get(
            "pris"
        )

        nytt = aktuell.get(
            "pris"
        )

        if not isinstance(
            gammalt,
            (int, float),
        ):
            continue

        if not isinstance(
            nytt,
            (int, float),
        ):
            continue

        if gammalt == nytt:
            continue

        prisandringar.append(
            {
                "vehicle_id":
                    vehicle_id,
                "bil":
                    _rubrik(
                        aktuell
                    ),
                "gammalt_pris":
                    gammalt,
                "dealer": aktuell.get("dealer"),
                "plats": aktuell.get("plats"),
                "nytt_pris":
                    nytt,
                "forandring":
                    nytt - gammalt,
                "miltal":
                    aktuell.get(
                        "miltal"
                    ),
                "url":
                    aktuell.get(
                        "url"
                    ),
            }
        )

    prisandringar.sort(
        key=lambda item:
        abs(
            item[
                "forandring"
            ]
        ),
        reverse=True,
    )

    forsvunna = [
        post
        for vehicle_id, post
        in gardagens.items()
        if vehicle_id
        not in dagens
    ]

    return {
        "nya": nya,
        "prisandringar":
            prisandringar,
        "forsvunna":
            forsvunna,
        "antal_idag":
            len(dagens),
        "antal_igar":
            len(gardagens),
    }


def _fyndfeedback() -> list[dict]:
    """Äldre värdeposter saknar score; använd den faktiskt sparade fyndfeedbacken."""
    observations = []
    for path in Path(FEEDBACK_DIR).glob("find_feedback_*.jsonl"):
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("typ") == "fynd":
                    observations.append({**row, "fyndscore": row.get("score"),
                                         "annonspris": row.get("pris")})
    return observations


def _fynd(
    datum: str,
    *, include_details: bool = False,
) -> list[dict]:

    require_strict_finding_model(model_metadata())

    annonser = (
        _senaste_per_dag_och_bil(
            _annonsobservationer()
        )
    )

    varderingar = (
        _senaste_per_dag_och_bil(
            _varderingar() + _fyndfeedback()
        )
    )

    dagens = {
        vehicle_id: post
        for (
            dag,
            vehicle_id,
        ), post in annonser.items()
        if dag == datum
    }

    senaste_vardering = {}

    for (
        dag,
        vehicle_id,
    ), post in varderingar.items():

        if dag != datum:
            continue

        tidigare = (
            senaste_vardering.get(
                vehicle_id
            )
        )

        if (
            tidigare is None
            or dag > tidigare[0]
        ):
            senaste_vardering[
                vehicle_id
            ] = (
                dag,
                post,
            )

    resultat = []
    market = bygg_marknadsunderlag([dict(car, annonspris=car.get("pris")) for car in dagens.values()]) if model_metadata().get("calibration") else None
    # Modellens tidsfeature måste vara lika i rapport och fyndmejl, även
    # om de körs vid olika klockslag på samma insamlade underlag.
    valuation_at = max((_parse_tid(car.get("tid")) for car in dagens.values()), default=None)

    for (
        vehicle_id,
        bil,
    ) in dagens.items():

        # Med kalibrerad modell värderas dagens hela bestånd på nytt.
        # Rapporten ska inte begränsas till gårdagens fyndkandidater.
        car = dict(bil, annonspris=bil.get("pris"), valuation_at=valuation_at)
        calibrated = bool(model_metadata().get("calibration"))
        prediction = _hamta_ml_borpris(car) if calibrated else None
        if calibrated and prediction is not None:
            mileage, price = car.get("miltal"), car.get("annonspris")
            if (not isinstance(mileage, (int, float)) or not MIN_MIL <= mileage <= MAX_MIL
                    or not isinstance(price, (int, float)) or price < MIN_KONTANTPRIS
                    or _ar_leasingannons(car)):
                continue
            vardering = berakna_fynd(car, market, ml_prediction=prediction,
                                     calibration=model_metadata()["calibration"])
            if vardering["niva"] is None:
                continue
            vardering["fyndscore"] = berakna_fyndscore(car, vardering)
        else:
            value = senaste_vardering.get(vehicle_id)
            if not value:
                continue
            vardering = value[1]
            # Äldre billigare eller lägre miltal får inte återuppliva ett fynd.
            if vardering.get("annonspris") != bil.get("pris"):
                continue
            if vardering.get("miltal") != bil.get("miltal"):
                continue

        score = vardering.get(
            "fyndscore"
        )

        diff = vardering.get(
            "diff"
        )

        if not isinstance(
            score,
            (int, float),
        ):
            continue

        if score < 60:
            continue

        if not isinstance(
            diff,
            (int, float),
        ):
            continue

        margin = vardering.get("fyndmarginal_kr")
        if margin is None:
            margin = required_margin(bil.get("modell"), bil.get("variant"), vardering.get("marknadsvarde") or 0)
        if diff < max(FYND_TROSKEL, margin):
            continue

        resultat.append(
            {
                "vehicle_id":
                    vehicle_id,
                "bil":
                    _rubrik(bil),
                "pris":
                    bil.get("pris"),
                "miltal":
                    bil.get("miltal"),
                "marknadsvarde":
                    vardering.get(
                        "marknadsvarde"
                    ),
                "diff":
                    diff,
                "score":
                    int(score),
                "fyndmarginal_kr": margin,
                "dealer": bil.get("dealer"),
                "plats": bil.get("plats"),
                "url":
                    bil.get("url"),
            }
        )

        if include_details:
            resultat[-1].update(car=dict(car, vehicle_id=vehicle_id), valuation=vardering)

    resultat.sort(
        key=lambda item:
        (
            item["score"],
            item["diff"],
        ),
        reverse=True,
    )

    return resultat


def _trender() -> dict:

    trender = (
        bygg_marknadstrender()
    )

    upp = []
    ned = []
    stabil = 0
    otillrackligt = 0

    for analys in (
        trender.values()
    ):

        trend = analys.get(
            "trend"
        )

        item = {
            "kategori":
                analys.get(
                    "kategori",
                    "",
                ),
            "trend":
                trend,
            "forandring_kr":
                analys.get(
                    "trendforandring_kr",
                    0,
                ),
            "forandring_procent":
                analys.get(
                    "trendforandring_procent",
                    0,
                ),
            "marknad_antal":
                analys.get(
                    "marknad_antal_senaste_dag",
                    0,
                ),
        }

        if trend == "upp":
            upp.append(item)

        elif trend == "ned":
            ned.append(item)

        elif trend == "stabil":
            stabil += 1

        else:
            otillrackligt += 1

    upp.sort(
        key=lambda item:
        abs(
            item[
                "forandring_procent"
            ]
        ),
        reverse=True,
    )

    ned.sort(
        key=lambda item:
        abs(
            item[
                "forandring_procent"
            ]
        ),
        reverse=True,
    )

    return {
        "upp": upp,
        "ned": ned,
        "stabil": stabil,
        "otillrackligt":
            otillrackligt,
        "totalt":
            len(trender),
    }


def _kort_kategori(
    kategori: str,
) -> str:

    delar = kategori.split(
        "|"
    )

    if len(delar) != 3:
        return kategori

    modell = delar[0].strip()
    variant = delar[1].strip()
    arsmodell = delar[2].strip()

    if len(variant) > 55:
        variant = (
            variant[:52]
            + "..."
        )

    return (
        f"{modell} "
        f"{variant} "
        f"{arsmodell}"
    )


def _bygg_rapport(
    datum: str,
    forandringar: dict,
    fynd: list[dict],
    trender: dict,
) -> str:

    rader = [
        "============================================================",
        (
            "FISKABILAR – DAGLIG "
            f"MARKNADSRAPPORT {datum}"
        ),
        "============================================================",
        "",
        "MARKNADSLÄGE",
        (
            "Observerade bilar idag: "
            f"{forandringar['antal_idag']}"
        ),
        (
            "Observerade bilar igår: "
            f"{forandringar['antal_igar']}"
        ),
        (
            f"Nya: {len(forandringar['nya'])} | "
            f"Prisändringar: "
            f"{len(forandringar['prisandringar'])} | "
            f"Försvunna: "
            f"{len(forandringar['forsvunna'])} | "
            f"Fynd: {len(fynd)}"
        ),
        "",
        "------------------------------------------------------------",
        "🆕 NYA ANNONSER",
        "------------------------------------------------------------",
    ]

    if forandringar["nya"]:

        for post in (
            forandringar["nya"][:20]
        ):
            rader.append(
                (
                    f"• {_rubrik(post)} | "
                    f"{post.get('miltal', '?')} mil | "
                    f"{_kr(post.get('pris'))}"
                )
            )

            if location := sales_location(post):
                rader.append(f"    {location}")

    else:
        rader.append(
            "Inga nya annonser idag."
        )

    rader += [
        "",
        "------------------------------------------------------------",
        "💰 PRISÄNDRINGAR",
        "------------------------------------------------------------",
    ]

    if forandringar[
        "prisandringar"
    ]:

        for item in (
            forandringar[
                "prisandringar"
            ][:30]
        ):

            pil = (
                "↓"
                if item[
                    "forandring"
                ] < 0
                else "↑"
            )

            rader.append(
                (
                    f"• {item['bil']} | "
                    f"{_kr(item['gammalt_pris'])} → "
                    f"{_kr(item['nytt_pris'])} "
                    f"{pil} "
                    f"{_diff(item['forandring'])}"
                )
            )

            if location := sales_location(item):
                rader.append(f"    {location}")

    else:
        rader.append(
            "Inga prisändringar idag."
        )

    rader += [
        "",
        "------------------------------------------------------------",
        "🚪 FÖRSVUNNA ANNONSER",
        "------------------------------------------------------------",
    ]

    if forandringar[
        "forsvunna"
    ]:

        for post in (
            forandringar[
                "forsvunna"
            ][:30]
        ):
            rader.append(
                (
                    f"• {_rubrik(post)} | "
                    f"{post.get('miltal', '?')} mil | "
                    f"{_kr(post.get('pris'))}"
                )
            )

            if location := sales_location(post):
                rader.append(f"    {location}")

    else:
        rader.append(
            "Inga annonser försvann sedan igår."
        )

    rader += [
        "",
        "------------------------------------------------------------",
        "⭐ DAGENS FYND",
        "------------------------------------------------------------",
    ]
    if model_metadata().get("calibration"):
        rader.append("Fynd kräver jämförbara annonser och marginal för modellens prisfel.")

    if fynd:

        for index, item in enumerate(
            fynd[:20],
            start=1,
        ):
            rader.append(
                (
                    f"{index:02d}. "
                    f"{item['bil']} | "
                    f"{item.get('miltal', '?')} mil | "
                    f"{_kr(item.get('pris'))} | "
                    f"score {item['score']}/100 | "
                    f"{_kr(item.get('diff'))} "
                    "under marknad"
                )
            )

            if location := sales_location(item):
                rader.append(f"    {location}")

            url = item.get("url")

            if url:
                rader.append(
                    f"    URL: {url}"
                )

    else:
        rader.append(
            "Inga fynd över fyndgränsen idag."
        )

    rader += [
        "",
        "------------------------------------------------------------",
        "📈 TREND",
        "------------------------------------------------------------",
        (
            f"UPP={len(trender['upp'])} | "
            f"NED={len(trender['ned'])} | "
            f"STABIL={trender['stabil']} | "
            f"OTILLRÄCKLIGT="
            f"{trender['otillrackligt']}"
        ),
    ]

    for item in trender["ned"][:10]:
        rader.append(
            (
                f"↓ {_kort_kategori(item['kategori'])} | "
                f"{_diff(item['forandring_kr'])} "
                f"({_procent(item['forandring_procent'])})"
            )
        )

    for item in trender["upp"][:10]:
        rader.append(
            (
                f"↑ {_kort_kategori(item['kategori'])} | "
                f"{_diff(item['forandring_kr'])} "
                f"({_procent(item['forandring_procent'])})"
            )
        )

    rader += [
        "",
        "------------------------------------------------------------",
        "🌐 FISKABILAR ANALYTICS",
        "------------------------------------------------------------",
        "Öppna den aktuella webben med marknadsdata,",
        "fynd, utfall och ML-statistik:",
        "",
        WEBB_URL,
        "",
        "============================================================",
    ]

    return "\n".join(rader)


def _rapportfil(datum: str | None = None) -> str:

    rapportdag = date.fromisoformat(datum) if datum else _nu().date()

    os.makedirs(
        DAILY_REPORT_KATALOG,
        exist_ok=True,
    )

    return os.path.join(
        DAILY_REPORT_KATALOG,
        (
            "daily_market_report_"
            f"{rapportdag:%Y-%m}.jsonl"
        ),
    )


def _las_rapportposter(fil: str) -> list[dict]:
    if not os.path.exists(fil):
        return []
    poster = []
    with open(fil, "r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                post = json.loads(line)
                if not isinstance(post, dict):
                    raise ValueError("Rapportposten är inte ett objekt")
            except (ValueError, TypeError) as exc:
                raise ValueError(f"Ogiltig rapportlogg {fil}:{number}") from exc
            poster.append(post)
    return poster


def _las_dagens_logg(datum: str) -> dict | None:
    return next((post for post in _las_rapportposter(_rapportfil(datum))
                 if post.get("datum") == datum), None)


def _spara_logg(post: dict) -> None:
    fil = _rapportfil(post["datum"])
    poster = [row for row in _las_rapportposter(fil) if row.get("datum") != post["datum"]]
    poster.append(post)
    poster.sort(key=lambda row: row.get("datum", ""))
    temporary = fil + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            for row in poster:
                handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(temporary, fil)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def skapa_och_skicka_rapport(
    force_email: bool = False,
    datum: str | None = None,
    no_email: bool = False,
) -> int:

    now = _nu()
    datum = date.fromisoformat(datum).isoformat() if datum else now.date().isoformat()

    befintlig = (
        _las_dagens_logg(
            datum
        )
    )

    try:

        forandringar = (
            _forandringar(
                datum
            )
        )

        fynd = _fynd(
            datum
        )

        trender = _trender()

        text = _bygg_rapport(
            datum,
            forandringar,
            fynd,
            trender,
        )

        post = {
            "datum": datum,
            "skapad":
                now.isoformat(
                    timespec="seconds"
                ),
            "webb_url":
                WEBB_URL,
            "nya":
                len(
                    forandringar[
                        "nya"
                    ]
                ),
            "prisandringar":
                len(
                    forandringar[
                        "prisandringar"
                    ]
                ),
            "forsvunna":
                len(
                    forandringar[
                        "forsvunna"
                    ]
                ),
            "fynd":
                len(fynd),
            "trend_upp":
                len(trender["upp"]),
            "trend_ned":
                len(trender["ned"]),
            "trend_stabil":
                trender["stabil"],
            "rapport":
                text,
            "email_skickat_tid": befintlig.get("email_skickat_tid") if befintlig else None,
            "email_skickat":
                bool(
                    befintlig
                    and befintlig.get(
                        "email_skickat"
                    )
                ),
        }

        _spara_logg(
            post
        )

        always(
            text
        )

        always(
            "[RAPPORT] Loggad: "
            f"{_rapportfil(datum)}"
        )

        always(
            "[RAPPORT] Fiskabilar Analytics: "
            f"{WEBB_URL}"
        )

        if no_email:
            always("[RAPPORT] Rapport sparad lokalt. Mejl är avstängt.")
            return 0

        if (
            post["email_skickat"]
            and not force_email
        ):
            always(
                "[RAPPORT] Dagens mejl "
                "är redan skickat."
            )
            return 0

        amne = (
            "Fiskabilar – daglig "
            f"marknadsrapport {datum}"
        )

        skickat = skicka_epost(
            amne,
            text,
        )

        post[
            "email_skickat"
        ] = bool(skickat or (befintlig and befintlig.get("email_skickat")))

        post[
            "email_skickat_tid"
        ] = (
            _nu().isoformat(
                timespec="seconds"
            )
            if skickat
            else befintlig.get("email_skickat_tid") if befintlig else None
        )

        _spara_logg(
            post
        )

        if skickat:
            always(
                "[RAPPORT] Mejl skickat "
                f"till {EPOST_TILL}"
            )
        else:
            always(
                "[RAPPORT] Mejl kunde inte "
                "skickas. Rapporten är "
                "ändå sparad."
            )

        return 0 if skickat else 1

    except Exception as exc:

        fallback = {
            "datum": datum,
            "skapad":
                now.isoformat(
                    timespec="seconds"
                ),
            "webb_url":
                WEBB_URL,
            "status": "FEL",
            "fel": str(exc),
            "rapport": (
                "FISKABILAR – DAGLIG "
                f"MARKNADSRAPPORT {datum}\n\n"
                "Rapporten kunde inte "
                "byggas komplett.\n\n"
                f"Fel: {exc}\n\n"
                "Fiskabilar Analytics:\n"
                f"{WEBB_URL}"
            ),
            "email_skickat": bool(befintlig and befintlig.get("email_skickat")),
            "email_skickat_tid": befintlig.get("email_skickat_tid") if befintlig else None,
        }

        try:
            _spara_logg(
                fallback
            )
        except Exception as log_exc:
            error(
                "[RAPPORT] Kunde inte "
                f"spara fallback-logg: {log_exc}"
            )

        error(
            "[RAPPORT] Fel vid "
            f"rapportgenerering: {exc}"
        )

        return 1


def main() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--force-email",
        action="store_true",
        help=(
            "Skicka dagens rapport igen "
            "även om den redan är skickad."
        ),
    )

    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        help="Dagen som ska sammanställas (ÅÅÅÅ-MM-DD); standard är idag i Sverige.",
    )

    parser.add_argument(
        "--no-email",
        action="store_true",
        help="Spara rapporten utan att skicka mejl.",
    )

    args = parser.parse_args()

    raise SystemExit(
        skapa_och_skicka_rapport(
            force_email=args.force_email,
            datum=args.date.isoformat() if args.date else None,
            no_email=args.no_email,
        )
    )


if __name__ == "__main__":
    main()
