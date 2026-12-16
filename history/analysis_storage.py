"""
Lagring och läsning av Fiskabilars historik.

Ansvarar för:

- vehicle identity
- canonical vehicle identity / aliases
- annonsnycklar
- JSONL-skrivning
- månadsvis filrotation
- migrering av äldre market_history.jsonl
- läsning av alla historikmånader
- historikindex
- historikdiagnostik för enskilda fordon

Trendanalysen ligger separat i analysis_trends.py.
"""

from app_logging.logger import debug, info

import glob
import json
import os
import shutil
from datetime import datetime
from zoneinfo import ZoneInfo
from scoring.score import FINDING_CONTEXT_FIELDS

from config import (
    HISTORIK_FIL,
    HISTORIK_KATALOG,
)

from .identity import (
    canonical_vehicle_id,
    resolve_vehicle_id,
)


TIDSZON = ZoneInfo(
    "Europe/Stockholm"
)


def _nu() -> str:
    return datetime.now(
        TIDSZON
    ).isoformat(
        timespec="seconds"
    )


def _annonsnyckel(
    bil: dict,
) -> str:
    """
    Canonical historiknyckel.

    Nya observationer använder canonical vehicle_id.

    Äldre nyckelformat finns kvar som fallback för att
    gamla historikposter fortfarande ska kunna läsas.
    """

    vehicle_id = bil.get(
        "vehicle_id"
    )

    if not vehicle_id:
        vehicle_id = resolve_vehicle_id(
            bil
        )

    vehicle_id = canonical_vehicle_id(
        vehicle_id
    )

    if vehicle_id:
        bil[
            "vehicle_id"
        ] = vehicle_id

        return str(
            vehicle_id
        )

    regnr = bil.get(
        "regnr"
    )

    if regnr:
        return (
            "reg:"
            f"{str(regnr).upper().replace(' ', '')}"
        )

    for value in (
        bil.get("annons_id"),
        bil.get("url"),
    ):
        if value:
            return str(
                value
            ).strip()

    return (
        f"kal:{str(bil.get('modell') or '').lower()}:"
        f"{bil.get('variant')}:"
        f"{bil.get('arsmodell')}:"
        f"{bil.get('miltal')}:"
        f"{bil.get('annonspris')}"
    )


def _manadsfil(observed_at: datetime | None = None) -> str:
    """
    Returnerar aktuell månads historikfil.

    Exempel:

        data/market_history/market_history_2026-08.jsonl
    """

    nu = observed_at or datetime.now(
        TIDSZON
    )

    return os.path.join(
        HISTORIK_KATALOG,
        f"market_history_{nu:%Y-%m}.jsonl",
    )


def _migrera_legacy() -> None:
    """
    Migrerar den gamla:

        data/market_history/market_history.jsonl

    till aktuell månadsfil.
    """

    legacy = HISTORIK_FIL

    aktuell = _manadsfil()

    if not os.path.exists(
        legacy
    ):
        return

    if os.path.exists(
        aktuell
    ):
        return

    os.makedirs(
        HISTORIK_KATALOG,
        exist_ok=True,
    )

    try:
        shutil.move(
            legacy,
            aktuell,
        )

        info(
            "[HISTORIK] Migrerade legacy-fil till: "
            f"{aktuell}"
        )

    except OSError as e:
        info(
            "[HISTORIK] Kunde inte migrera legacy-fil: "
            f"{e}"
        )


def _historikfiler() -> list[str]:
    os.makedirs(
        HISTORIK_KATALOG,
        exist_ok=True,
    )

    filer = glob.glob(
        os.path.join(
            HISTORIK_KATALOG,
            "market_history_*.jsonl",
        )
    )

    if os.path.exists(
        HISTORIK_FIL
    ):
        filer.append(
            HISTORIK_FIL
        )

    return sorted(
        set(filer)
    )


def _skriv(
    post: dict,
) -> None:
    os.makedirs(
        HISTORIK_KATALOG,
        exist_ok=True,
    )

    _migrera_legacy()

    fil = _manadsfil(datetime.fromisoformat(post["tid"]).astimezone(TIDSZON))

    with open(
        fil,
        "a",
        encoding="utf-8",
    ) as f:
        f.write(
            json.dumps(
                post,
                ensure_ascii=False,
                separators=(
                    ",",
                    ":",
                ),
            )
            + "\n"
        )


def spara_annonsobservation(
    bil: dict,
    *, observed_at: datetime | None = None,
) -> None:
    """
    Sparar en komplett marknadsobservation.

    vehicle_id är den permanenta identiteten för det fysiska
    fordonet. Annons-ID och URL sparas fortfarande som diagnostik.
    """

    if observed_at is not None and observed_at.utcoffset() is None:
        raise ValueError("Observationstiden måste innehålla tidszon.")

    vehicle_id = resolve_vehicle_id(
        bil
    )

    vehicle_id = canonical_vehicle_id(
        vehicle_id
    )

    bil[
        "vehicle_id"
    ] = vehicle_id

    post = {
        "typ": "annons",
        "tid": observed_at.astimezone(TIDSZON).isoformat(timespec="seconds") if observed_at else _nu(),
        "dealer": bil.get("dealer"),
        "plats": bil.get("plats"),
        "urls": bil.get("urls") or ([bil["url"]] if bil.get("url") else []),
        "kallor": bil.get("kallor") or ([bil["kalla"]] if bil.get("kalla") else []),
        "marke_slug": bil.get("marke_slug"),
        "modell_slug": bil.get("modell_slug"),

        "vehicle_id": vehicle_id,

        "annons_nyckel": _annonsnyckel(
            bil
        ),

        "annons_id": bil.get(
            "annons_id"
        ),

        "regnr": bil.get(
            "regnr"
        ),

        "vin": bil.get(
            "vin"
        ),

        "modell": bil.get(
            "modell"
        ),

        "variant": bil.get(
            "variant"
        ),

        "arsmodell": bil.get(
            "arsmodell"
        ),

        "miltal": bil.get(
            "miltal"
        ),

        "pris": bil.get(
            "annonspris"
        ),

        "utrustningsniva": bil.get(
            "utrustningsniva"
        ),

        "dragkrok": bool(
            bil.get("dragkrok")
        ),

        "varmare": bool(
            bil.get("varmare")
        ),

        "volvo_selekt": bool(
            bil.get("volvo_selekt")
        ),

        "stor_batteri": bool(
            bil.get("stor_batteri")
        ),

        "url": (
            bil.get("urls")
            or [
                bil.get("url")
            ]
        )[0]
        if (
            bil.get("urls")
            or bil.get("url")
        )
        else None,
    }

    post.update({field: bil.get(field) for field in FINDING_CONTEXT_FIELDS})
    _skriv(
        post
    )


def spara_marknadsvardesobservation(
    bil: dict,
    vardering: dict,
    score: int | None = None,
) -> None:
    """
    Sparar modellens värdering.

    Även värdeobservationen kopplas till samma canonical
    vehicle_id som annonsobservationen.
    """

    vehicle_id = resolve_vehicle_id(
        bil
    )

    vehicle_id = canonical_vehicle_id(
        vehicle_id
    )

    bil[
        "vehicle_id"
    ] = vehicle_id

    diagnostik = (
        vardering.get(
            "marknadsdiagnostik"
        )
        or {}
    )

    post = {
        "typ": "marknadsvarde",

        "tid": _nu(),

        "vehicle_id": vehicle_id,

        "annons_nyckel": _annonsnyckel(
            bil
        ),

        "modell": bil.get(
            "modell"
        ),

        "variant": bil.get(
            "variant"
        ),

        "arsmodell": bil.get(
            "arsmodell"
        ),

        "miltal": bil.get(
            "miltal"
        ),

        "annonspris": bil.get(
            "annonspris"
        ),

        "marknadsvarde": vardering.get(
            "marknadsvarde"
        ),

        "diff": vardering.get(
            "diff"
        ),

        "fyndscore": score,
        "fyndmarginal_kr": vardering.get("fyndmarginal_kr"),
        "fyndprocent": vardering.get(
            "fyndprocent"
        ),

        "jamforelseantal": vardering.get(
            "jamforelseantal"
        ),

        "underlagsstyrka": vardering.get(
            "underlagsstyrka"
        ),

        "median_justerat": diagnostik.get(
            "median_justerat"
        ),
    }

    _skriv(
        post
    )


def _pris_ar_orimligt(
    pris,
) -> bool:
    """
    Returnerar True för prisnivåer som är misstänkta i
    bilhistoriken.

    Normala bilpriser ligger här ungefär i spannet
    100 000–999 999 kr. Vi vill särskilt fånga:

        X XXX kr
        XX XXX kr
        X XXX XXX kr
        XX XXX XXX kr

    Funktionen används endast för DEBUG-diagnostik och
    ändrar inte historikposten.
    """

    return (
        isinstance(
            pris,
            (int, float),
        )
        and not isinstance(
            pris,
            bool,
        )
        and (
            0 < pris < 100_000
            or pris >= 1_000_000
        )
    )


def _logga_orimligt_pris(
    post: dict,
    fil: str,
) -> None:
    """
    Loggar endast extremt höga priser.

    Låga priser, exempelvis gamla leasing-/månadspriser,
    skrivs inte längre ut i debug-loggen.
    """

    pris = post.get(
        "pris"
    )

    if not (
        isinstance(
            pris,
            (int, float),
        )
        and not isinstance(
            pris,
            bool,
        )
        and pris >= 1_000_000
    ):
        return

    debug(
        "[DEBUG][EXTREMT PRIS] "
        f"{pris:,.0f} kr".replace(
            ",",
            " ",
        )
        + "\n"
        f"  fil={fil}\n"
        f"  typ={post.get('typ')}\n"
        f"  datum={post.get('tid')}\n"
        f"  bil={post.get('modell')} {post.get('variant')}\n"
        f"  årsmodell={post.get('arsmodell')}\n"
        f"  mil={post.get('miltal')}\n"
        f"  regnr={post.get('regnr')}\n"
        f"  vehicle_id={post.get('vehicle_id')}\n"
        f"  annons_id={post.get('annons_id')}\n"
        f"  url={post.get('url')}"
    )


def _las_observationer() -> list[dict]:
    observationer = []
    for fil in _historikfiler():
        with open(fil, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    post = json.loads(line)
                    if not isinstance(post, dict):
                        raise ValueError("Historikposten är inte ett objekt")
                except (ValueError, TypeError) as exc:
                    raise ValueError(f"Ogiltig marknadshistorik {fil}:{number}") from exc
                _logga_orimligt_pris(post, fil)
                observationer.append(post)
    return observationer


def _canonical_post_vehicle_id(
    post: dict,
) -> str | None:
    """
    Översätter både nya och gamla vehicle_id till
    aktuell canonical identity.

    Om posten saknar vehicle_id returneras None.
    """

    vehicle_id = post.get(
        "vehicle_id"
    )

    if not vehicle_id:
        return None

    return canonical_vehicle_id(
        str(vehicle_id)
    )


def bygg_historikindex() -> dict[str, dict]:
    """
    Bygger historikindex.

    Alla vehicle_id normaliseras genom identity store innan
    de placeras i indexet.

    Det innebär att en gammal identity som senare blivit
    alias till en canonical identity automatiskt hamnar
    tillsammans med den nya identiteten.

    Äldre poster utan vehicle_id använder annons_nyckel
    som fallback.
    """

    index: dict[str, dict] = {}

    for post in _las_observationer():

        nyckel = _canonical_post_vehicle_id(
            post
        )

        if not nyckel:
            nyckel = post.get(
                "annons_nyckel"
            )

        if not nyckel:
            continue

        data = index.setdefault(
            nyckel,
            {
                "annonser": [],
                "varderingar": [],
                "senaste_annons_tid": None,
            },
        )

        typ = post.get(
            "typ"
        )

        if typ == "annons":
            data[
                "annonser"
            ].append(
                post
            )

            tid = _parse_tid(
                post.get("tid")
            )

            if tid is not None:
                senaste = data.get(
                    "senaste_annons_tid"
                )

                if (
                    senaste is None
                    or tid > senaste
                ):
                    data[
                        "senaste_annons_tid"
                    ] = tid

        elif typ == "marknadsvarde":
            data[
                "varderingar"
            ].append(
                post
            )

    return index


def _parse_tid(
    value,
) -> datetime | None:
    if not value:
        return None

    try:
        dt = datetime.fromisoformat(
            value
        )

    except (
        TypeError,
        ValueError,
    ):
        return None

    if dt.tzinfo is None:
        dt = dt.replace(
            tzinfo=TIDSZON
        )

    return dt


def berakna_historik(
    bil: dict,
    historikindex: dict[str, dict],
) -> dict:
    """
    Beräknar historiska nyckeltal för aktuell bil.
    """

    vehicle_id = resolve_vehicle_id(
        bil
    )

    vehicle_id = canonical_vehicle_id(
        vehicle_id
    )

    bil[
        "vehicle_id"
    ] = vehicle_id

    nyckel = (
        vehicle_id
        or _annonsnyckel(
            bil
        )
    )

    data = (
        historikindex.get(
            nyckel
        )
        or {}
    )

    annonser = list(
        data.get(
            "annonser"
        )
        or []
    )

    varderingar = list(
        data.get(
            "varderingar"
        )
        or []
    )

    annonser.sort(
        key=lambda x:
        x.get(
            "tid"
        )
        or ""
    )

    varderingar.sort(
        key=lambda x:
        x.get(
            "tid"
        )
        or ""
    )

    priser = [
        post.get(
            "pris"
        )
        for post in annonser
        if isinstance(
            post.get(
                "pris"
            ),
            (int, float),
        )
    ]

    historik = {
        "historik_observationer": len(
            annonser
        ),
        "historik_dagar": 0,
        "historik_forsta_pris": None,
        "historik_senaste_pris": None,
        "historik_prisforandring": 0,
        "historik_prisfall": 0,
        "historik_marknadsvarde": None,
        "historik_marknadsvarde_forandring": None,
        "historik_marknadsvarde_observationer": len(
            varderingar
        ),
    }

    if annonser:

        historik[
            "historik_forsta_pris"
        ] = (
            priser[0]
            if priser
            else None
        )

        historik[
            "historik_senaste_pris"
        ] = (
            priser[-1]
            if priser
            else None
        )

        if priser:

            historik[
                "historik_prisforandring"
            ] = (
                priser[-1]
                - priser[0]
            )

            historik[
                "historik_prisfall"
            ] = max(
                0,
                priser[0]
                - priser[-1],
            )

        forsta_tid = _parse_tid(
            annonser[0].get(
                "tid"
            )
        )

        if forsta_tid:

            nu = datetime.now(
                TIDSZON
            )

            historik[
                "historik_dagar"
            ] = max(
                0,
                (
                    nu
                    - forsta_tid
                ).days,
            )

    marknadsvarden = [
        post.get(
            "marknadsvarde"
        )
        for post in varderingar
        if isinstance(
            post.get(
                "marknadsvarde"
            ),
            (int, float),
        )
    ]

    if marknadsvarden:

        historik[
            "historik_marknadsvarde"
        ] = (
            marknadsvarden[-1]
        )

        if len(
            marknadsvarden
        ) >= 2:

            historik[
                "historik_marknadsvarde_forandring"
            ] = (
                marknadsvarden[-1]
                - marknadsvarden[0]
            )

    return historik
