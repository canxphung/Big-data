"""Real tests for IrrigationModel, ChatbotModel, FeatureEngineering, and ModelRegistry."""
import os
import sys
import tempfile
import unittest

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

from src.core.model_registry import ModelRegistry  # noqa: E402
from src.database import init_db, reconfigure_engine  # noqa: E402
from src.models.chatbot_model import ChatbotModel  # noqa: E402
from src.models.feature_engineering import FeatureEngineering  # noqa: E402
from src.models.irrigation_model import IrrigationModel  # noqa: E402


class ModelsAndRegistryTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.prev_model_dir = os.environ.get("MODEL_STORAGE_PATH")
        os.environ["MODEL_STORAGE_PATH"] = os.path.join(self.tmpdir.name, "models")
        reconfigure_engine(f"sqlite:///{os.path.join(self.tmpdir.name, 'test_models.db')}")
        init_db()

    def tearDown(self):
        if self.prev_model_dir is None:
            os.environ.pop("MODEL_STORAGE_PATH", None)
        else:
            os.environ["MODEL_STORAGE_PATH"] = self.prev_model_dir
        self.tmpdir.cleanup()

    def test_feature_engineering_normalizes_10_sensors_dict_and_df(self):
        sample = {
            "temperature": 20.0,
            "humidity": 50.0,
            "light_level": 6553.5,
            "soil_moisture": 40.0,
            "co2": 1000.0,
            "soil_temperature": 20.0,
            "soil_ph": 7.0,
            "soil_ec": 2.0,
            "water_level": 80.0,
            "water_flow": 6.0,
        }
        norm_dict = FeatureEngineering.normalize_data(sample)
        self.assertEqual(len(norm_dict), 10)
        self.assertAlmostEqual(norm_dict["soil_moisture"], 0.4, places=3)
        self.assertAlmostEqual(norm_dict["soil_ph"], 0.5, places=3)

        import pandas as pd

        norm_df = FeatureEngineering.normalize_data(pd.DataFrame([sample]))
        self.assertIn("light", norm_df.columns)
        self.assertAlmostEqual(float(norm_df["soil_moisture"].iloc[0]), 0.4, places=3)

    def test_irrigation_model_train_save_load_predict_with_scaler(self):
        registry = ModelRegistry()
        model = registry.train_new_model("irrigation")
        self.assertIsNotNone(model.model)
        self.assertTrue(os.path.exists(model.model_path))

        # Reload from disk via registry
        reloaded = registry.get_model("irrigation", reload=True)
        self.assertIsInstance(reloaded, IrrigationModel)

        dry_pred = reloaded.predict({
            "soil_moisture": 18.0,
            "temperature": 34.0,
            "humidity": 40.0,
            "water_level": 75.0,
        })
        self.assertTrue(dry_pred["should_irrigate"])
        self.assertGreater(dry_pred["confidence"], 0.5)

        empty_tank_pred = reloaded.predict({
            "soil_moisture": 18.0,
            "water_level": 5.0,
        })
        self.assertFalse(empty_tank_pred["should_irrigate"])

        imp = reloaded.get_feature_importance()
        self.assertEqual(len(imp), 13)  # 10 sensors + 3 time features

        available = registry.list_available_models()
        self.assertIn("irrigation", available)
        self.assertEqual(len(available["irrigation"]), 1)

    def test_chatbot_model_intents_and_vietnamese_entities(self):
        registry = ModelRegistry()
        bot = registry.get_model("chatbot")
        self.assertIsInstance(bot, ChatbotModel)
        self.assertGreaterEqual(len(bot.intents), 15)

        cases = [
            ("Kiểm tra độ ẩm đất nhà kính 2 khu 3", "query_soil_moisture", "gh02", "z3"),
            ("Độ pH đất ở gh03 z4 bao nhiêu?", "query_soil_ph", "gh03", "z4"),
            ("EC đất ở zone 2 thế nào?", "query_soil_ec", None, "z2"),
            ("Mực nước bồn chứa nhà kính 1 còn không?", "query_water_level", "gh01", None),
            ("Lưu lượng nước ở z1 đang bao nhiêu?", "query_water_flow", None, "z1"),
            ("So sánh 4 zone của gh01", "compare_zones", "gh01", None),
            ("Có cảnh báo nào đang mở ở gh02 không?", "query_alerts", "gh02", None),
            ("Bật máy bơm gh01 z2 trong 12 phút", "turn_on_pump", "gh01", "z2"),
        ]
        for text, exp_intent, exp_gh, exp_zone in cases:
            res = bot.predict(text)
            self.assertEqual(res["intent"], exp_intent, text)
            if exp_gh:
                self.assertEqual(res["entities"].get("greenhouse_id"), exp_gh, text)
            if exp_zone:
                self.assertEqual(res["entities"].get("zone_id"), exp_zone, text)


if __name__ == "__main__":
    unittest.main()
