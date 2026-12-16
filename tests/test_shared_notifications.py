from contextlib import ExitStack
import copy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, MagicMock
import pandas as pd

from reporting import notify_findings as notify
from reporting import daily_market_report as report
from valuation import market_value
import main as app
from sources.errors import SourceFetchError
from ml import predict_market_value as prediction
from ml.features import EPOCH


def decision(identity="car"):
    return {"car": {"vehicle_id": identity, "modell": "v60", "variant": "T6 AWD", "arsmodell": 2024,
                    "annonspris": 350000, "miltal": 5000, "url": f"https://example.test/{identity}"},
            "valuation": {"niva": "FYND", "marknadsvarde": 400000, "diff": 50000, "fyndmarginal_kr": 20000},
            "score": 80}


class SharedNotificationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.mocks = {}
        defaults = {"ladda_state": {}, "spara_state": None, "spara_marknadsvardesobservation": None,
                    "spara_fyndfeedback": None, "redan_notifierad": False, "markera_notifierad": None,
                    "_skicka_kandidat": True}
        for name, result in defaults.items():
            self.mocks[name] = self.stack.enter_context(patch.object(notify, name, return_value=result))

    def test_only_deduplication_separates_report_findings_from_email_notifications(self):
        rows = [decision("new"), decision("old")]
        self.mocks["redan_notifierad"].side_effect = [False, True]
        with patch.object(report, "_fynd", return_value=rows) as evaluate:
            stats = notify.run("2026-12-16")
        evaluate.assert_called_once_with("2026-12-16", include_details=True)
        self.assertEqual(stats["findings"], 2)
        self.assertEqual(stats["already_notified"], 1)
        self.assertEqual(stats["emails_sent"], 1)
        car, value, score = self.mocks["_skicka_kandidat"].call_args.args
        self.assertEqual((value, score), (rows[0]["valuation"], rows[0]["score"]))
        self.assertEqual(car["urls"], [car["url"]])
        self.assertEqual(self.mocks["markera_notifierad"].call_args.args[0]["vehicle_id"], "new")

    def test_unapproved_model_cannot_feed_either_report_or_notifications(self):
        with patch.object(report, "model_metadata", return_value={"model_type": "linear_regression", "calibration": {"version": 1}}), patch.object(report, "_annonsobservationer") as read:
            with self.assertRaisesRegex(RuntimeError, "strikta fyndkontrollen"):
                report._fynd("2026-12-16")
            with self.assertRaisesRegex(RuntimeError, "strikta fyndkontrollen"):
                notify.run("2026-12-16")
        read.assert_not_called()
        self.mocks["_skicka_kandidat"].assert_not_called()

    def test_legacy_valuation_entry_point_cannot_bypass_the_strict_model(self):
        metadata = {"model_type": "linear_regression", "calibration": {"version": 1}}
        car = {"modell": "v60", "variant": "t6 awd", "arsmodell": 2024, "miltal": 5000}
        with patch.object(market_value, "model_metadata", return_value=metadata), patch.object(market_value, "prediktera_borpris") as predict:
            with self.assertRaisesRegex(RuntimeError, "strikta fyndkontrollen"):
                market_value._hamta_ml_borpris(car)
        predict.assert_not_called()

    def test_report_and_notifications_use_identical_actual_model_and_score_calculations(self):
        ads = [{"vehicle_id": f"car{i}", "tid": "2026-12-16T08:00:00+01:00", "modell": "v60",
                "variant": "T6 AWD", "arsmodell": 2024, "miltal": 5000,
                "pris": 350000 if i == 0 else 400000, "url": f"https://example.test/{i}"} for i in range(8)]
        profile = {"version": 1, "groups": {}, "global": {"overvaluation_kr": 0, "error_margin_kr": 20000}}
        with ExitStack() as stack:
            for name, value in (("_annonsobservationer", ads), ("_varderingar", []), ("_fyndfeedback", []),
                                ("model_metadata", {"model_type": "random_forest", "calibration": profile}), ("_hamta_ml_borpris", 400000)):
                stack.enter_context(patch.object(report, name, return_value=value))
            stack.enter_context(patch.object(report, "canonical_vehicle_id", side_effect=lambda x: x))
            stack.enter_context(patch.object(market_value, "_hamta_ml_borpris", return_value=400000))
            daily = report._fynd("2026-12-16")
            stats = notify.run("2026-12-16")
        self.assertEqual(len(daily), 1)
        self.assertEqual(stats["findings"], len(daily))
        car, value, score = self.mocks["_skicka_kandidat"].call_args.args
        self.assertEqual(car["vehicle_id"], daily[0]["vehicle_id"])
        self.assertEqual(value["marknadsvarde"], daily[0]["marknadsvarde"])
        self.assertEqual(value["diff"], daily[0]["diff"])
        self.assertEqual(score, daily[0]["score"])

    def test_no_email_evaluates_same_findings_without_marking_them_as_sent(self):
        with patch.object(report, "_fynd", return_value=[decision()]):
            stats = notify.run("2026-12-16", no_email=True)
        self.assertEqual(stats["findings"], 1)
        self.assertEqual(stats["eligible_notifications"], 1)
        for name in ("_skicka_kandidat", "markera_notifierad", "spara_state"):
            self.mocks[name].assert_not_called()

    def test_prediction_uses_snapshot_time_instead_of_the_wall_clock(self):
        stamp = pd.Timestamp("2026-12-16T08:01:00+01:00")
        model = MagicMock()
        model.predict.return_value = [400000]
        with patch.object(prediction, "modell_finns", return_value=True), patch.object(prediction, "ladda_modell", return_value=model):
            self.assertEqual(prediction.prediktera_borpris("v60", 5000, 2024, "t6 awd", as_of=stamp), 400000)
        features = model.predict.call_args.args[0]
        expected = (stamp.tz_convert("UTC") - EPOCH).total_seconds() / 86400
        self.assertEqual(features.iloc[0]["ObservationDays"], expected)

    def test_report_values_every_car_at_the_same_latest_collection_time(self):
        ads = [{"vehicle_id": str(i), "tid": f"2026-12-16T08:0{i}:00+01:00", "modell": "v60",
                "variant": "T6 AWD", "arsmodell": 2024, "miltal": 5000, "pris": 350000} for i in range(2)]
        with patch.object(report, "_annonsobservationer", return_value=ads), patch.object(report, "_varderingar", return_value=[]), patch.object(report, "_fyndfeedback", return_value=[]), patch.object(report, "canonical_vehicle_id", side_effect=lambda x: x), patch.object(report, "model_metadata", return_value={"model_type":"random_forest","calibration": {"version": 1}}), patch.object(report, "_hamta_ml_borpris", return_value=400000) as predict, patch.object(report, "berakna_fynd", return_value={"niva": None}):
            report._fynd("2026-12-16")
        self.assertEqual(predict.call_count, 2)
        self.assertTrue(all(call.args[0]["valuation_at"] == datetime.fromisoformat(ads[1]["tid"]) for call in predict.call_args_list))

    def test_partial_mail_failure_preserves_successful_receipts_and_fails_the_job(self):
        state = {}
        saved = []
        self.mocks["ladda_state"].return_value = state
        self.mocks["markera_notifierad"].side_effect = lambda car, data: data.update({car["vehicle_id"]: True})
        self.mocks["spara_state"].side_effect = lambda data: saved.append(copy.deepcopy(data))
        self.mocks["_skicka_kandidat"].side_effect = [True, False]
        with patch.object(report, "_fynd", return_value=[decision("sent"), decision("failed")]):
            with self.assertRaisesRegex(RuntimeError, "kunde inte skickas"):
                notify.run("2026-12-16")
        self.assertEqual(saved, [{"sent": True}, {"sent": True}])
        self.assertEqual(self.mocks["markera_notifierad"].call_count, 1)

    def test_invalid_collection_status_cannot_send_from_old_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "collection.json"
            for data in ({"observed_at": "2026-12-16T01:55:00+01:00", "date": "2026-12-15", "ads": 10},
                         {"observed_at": "2026-12-16T01:55:00", "date": "2026-12-16", "ads": 10},
                         {"observed_at": "2026-12-16T01:55:00+01:00", "date": "2026-12-16", "ads": 0}):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    notify.collection_day(path)
            path.write_text(json.dumps({"observed_at": "2026-12-15T23:55:00+00:00", "date": "2026-12-16", "ads": 10}))
            self.assertEqual(notify.collection_day(path), "2026-12-16")

    def test_delayed_explicit_job_fetches_outside_active_hours(self):
        with patch.object(app, "inom_aktiv_tid", return_value=False), patch.object(app, "hamta_alla_annonser", side_effect=SourceFetchError("fetch attempted")) as fetch:
            with self.assertRaisesRegex(SourceFetchError, "fetch attempted"):
                app.main(collect_only=True, run_now=True)
            fetch.assert_called_once()

    def test_local_default_still_respects_active_hours(self):
        with patch.object(app, "inom_aktiv_tid", return_value=False), patch.object(app, "hamta_alla_annonser") as fetch:
            app.main()
            fetch.assert_not_called()
