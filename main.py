"""
Fiskabilar - huvudscript.

Huvudflöde:
1. Kontrollera aktiv tid.
2. Hämta annonser.
3. Deduplicera.
4. Uppdatera state.
5. Kör identity-diagnostik.
6. Läs och berika med historik, trend och annonsens livscykel.
7. Spara dagens annonsobservationer.
8. Bygg marknadsunderlag.
9. Processa kandidater.
10. Kör trendanalys.
11. Spara state.
12. Skriv diagnostik och sammanfattning.

Detaljerad logik ligger i pipeline-modulerna.
"""

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from history.atomic_storage import atomic_output

from app_logging.logger import (
    info,
    debug_timer,
    configure_from_argv,
)

from config import AKTIVA_KALLOR
from matching.deduplicate import deduplicera

from history.state import (
    ladda_state,
    spara_state,
    uppdatera_och_berika,
)

from history.identity import (
    logga_identity_diagnostik,
)

from history.analysis import (
    bygg_historikindex,
    berika_med_historik,
    spara_annonsobservation,
    bygg_marknadstrender,
)

from valuation.market_value import bygg_marknadsunderlag

from pipeline.fetching import (
    inom_aktiv_tid,
    hamta_alla_annonser,
)

from pipeline.candidates import processa_kandidater

from pipeline.diagnostics import (
    skriv_diagnostik,
    skriv_sammanfattning,
    skriv_livscykel_diagnostik,
)


def main(evening: bool = False, *, collect_only: bool = False, run_now: bool = False):
    info(
        "\n=== Bilfyndfilter startar ===\n"
    )

    if not (evening or run_now) and not inom_aktiv_tid():
        info(
            "Utanför aktiv tid. Avslutar."
        )
        return

    # ------------------------------------------------------------
    # HÄMTNING
    # ------------------------------------------------------------

    raa_annonser = hamta_alla_annonser(
        AKTIVA_KALLOR
    )
    # En komplett insamling är en ögonblicksbild, även om hämtningen
    # passerat midnatt. Använd samma verkliga sluttid för alla annonser.
    observed_at = datetime.now(ZoneInfo("Europe/Stockholm"))

    info(
        f"Totalt {len(raa_annonser)} "
        "annonser innan dedup"
    )

    if not raa_annonser:
        raise RuntimeError("Kvällskörningen fick inga annonser; befintlig historik behålls.")

    bilar = deduplicera(
        raa_annonser
    )

    info(
        f"{len(bilar)} "
        "unika bilar efter dedup"
    )

    # ------------------------------------------------------------
    # STATE / IDENTITY
    # ------------------------------------------------------------

    state = ladda_state()

    bilar = uppdatera_och_berika(
        bilar,
        state,
    )

    # Identity resolution körs redan av
    # uppdatera_och_berika().
    #
    # Diagnostiken körs därför först här, när alla bilar
    # har fått sitt vehicle_id.
    try:
        logga_identity_diagnostik(
            bilar
        )

    except Exception as e:
        info(
            "[IDENTITY] Kunde inte skriva "
            f"identity-diagnostik: {e}"
        )

    # ------------------------------------------------------------
    # HISTORIK / LIFECYCLE
    # ------------------------------------------------------------

    # Historikindexet byggs före dagens observationer sparas.
    # Det innebär att historik, trend och lifecycle baseras
    # på tidigare körningar.
    with debug_timer(
        "Bygg historikindex"
    ):
        historikindex = bygg_historikindex()

    # ------------------------------------------------------------
    # ANNONSENS LIVSCYKEL
    # ------------------------------------------------------------

    # Livscykeldiagnostiken jämför dagens population
    # med historikindexet.
    #
    # Därmed kan vi redan denna körning se:
    #
    # - NY
    # - AKTIV
    # - ÅTERKOMMEN
    # - FÖRSVUNNEN
    #
    # Den påverkar inte score eller valuation.
    try:
        with debug_timer(
            "Annonsens livscykel"
        ):
            skriv_livscykel_diagnostik(
                bilar,
                historikindex,
            )

    except Exception as e:
        info(
            "[LIFECYCLE] Kunde inte skriva "
            f"livscykeldiagnostik: {e}"
        )

    # ------------------------------------------------------------
    # HISTORIKBERIKNING
    # ------------------------------------------------------------

    with debug_timer(
        "Historikberikning"
    ):
        for bil in bilar:
            try:
                # berika_med_historik() lägger på:
                #
                # - långtidshistorik
                # - marknadstrend
                # - annonsens livscykel
                #
                # Lifecycle påverkar inte score eller valuation.
                berika_med_historik(
                    bil,
                    historikindex,
                )

            except Exception as e:
                info(
                    "[HISTORIK] Kunde inte läsa "
                    f"historik för annons: {e}"
                )

    # Dagens observation sparas först efter att historiken
    # har beräknats. Nästa körning kan då se dagens observation.
    for bil in bilar:
        try:
            spara_annonsobservation(
                bil, observed_at=observed_at
            )

        except Exception as e:
            info(
                "[HISTORIK] Kunde inte spara "
                f"annonsobservation: {e}"
            )
            raise

    # ------------------------------------------------------------
    # MARKNAD
    # ------------------------------------------------------------

    if collect_only:
        # Träna på den färska insamlingen innan rapport och fyndmejl
        # gör sin gemensamma bedömning. Inga notiser markeras här.
        spara_state(state)
        return {"observed_at": observed_at.isoformat(timespec="seconds"),
                "date": observed_at.date().isoformat(), "ads": len(bilar)}

    marknadsunderlag = bygg_marknadsunderlag(
        bilar
    )

    info(
        f"{len(marknadsunderlag)} "
        "marknadskategorier byggda"
    )

    # ------------------------------------------------------------
    # KANDIDATER / VALUATION / SCORE / MEJL
    # ------------------------------------------------------------

    statistik, kandidater = processa_kandidater(
        bilar=bilar,
        marknadsunderlag=marknadsunderlag,
        state=state,
    )

    # ------------------------------------------------------------
    # TRENDANALYS
    # ------------------------------------------------------------

    try:
        bygg_marknadstrender()

    except Exception as e:
        info(
            "[TREND] Kunde inte köra "
            f"trendanalysen: {e}"
        )

    # ------------------------------------------------------------
    # STATE
    # ------------------------------------------------------------

    spara_state(
        state
    )

    # ------------------------------------------------------------
    # DIAGNOSTIK
    # ------------------------------------------------------------

    skriv_diagnostik(
        kandidater
    )

    skriv_sammanfattning(
        statistik
    )
    return {"observed_at": observed_at.isoformat(timespec="seconds"),
            "date": observed_at.date().isoformat(), "ads": len(bilar)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evening", action="store_true",
                        help="Kör datainsamlingen även efter kl. 22.")
    parser.add_argument("--collection-status", type=Path,
                        help="Spara datum och tid för en fullständigt lyckad insamling.")
    parser.add_argument("--collect-only", action="store_true", help="Samla data inför modellträningen; bedöm fynd separat efteråt.")
    parser.add_argument("--run-now", action="store_true", help="Utför en uttryckligen startad körning även utanför schemats tidsfönster.")
    args, _ = parser.parse_known_args()
    configure_from_argv()
    result = main(evening=args.evening, collect_only=args.collect_only, run_now=args.run_now)
    if args.collection_status and result:
        args.collection_status.parent.mkdir(parents=True, exist_ok=True)
        with atomic_output(args.collection_status) as temporary:
            temporary.write_text(json.dumps(result, ensure_ascii=False) + "\n")
