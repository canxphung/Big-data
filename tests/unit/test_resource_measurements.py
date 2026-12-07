import importlib.util
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("measure_resources", ROOT / "scripts" / "measure_resources.py")
resources = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(resources)


class ResourceMeasurementTest(unittest.TestCase):
    def test_docker_units_and_io(self):
        self.assertEqual(resources.byte_count("666.7MiB"), int(666.7 * 1024**2))
        self.assertEqual(resources.byte_count("1.5 GB"), 1_500_000_000)
        self.assertEqual(resources.io_bytes("1kB / 2KiB"), [1000, 2048])
        with self.assertRaises(ValueError):
            resources.byte_count("unknown")

    def test_summary_uses_sample_totals_not_sum_of_service_peaks(self):
        samples = [
            {"total_memory_bytes": 100, "total_cpu_percent": 4, "host_disk_free_bytes": 90,
             "containers": [{"service": "a", "cpu_percent": 4, "memory_bytes": 100, "rw_bytes": 1}]},
            {"total_memory_bytes": 150, "total_cpu_percent": 8, "host_disk_free_bytes": 80,
             "containers": [{"service": "a", "cpu_percent": 3, "memory_bytes": 50, "rw_bytes": 2},
                            {"service": "b", "cpu_percent": 5, "memory_bytes": 100, "rw_bytes": 3}]},
        ]
        summary = resources.summarize(samples)
        self.assertEqual(summary["total_memory_bytes_max"], 150)
        self.assertEqual(summary["total_memory_bytes_p95"], 150)
        self.assertEqual(summary["services"]["a"]["memory_bytes_max"], 100)
        self.assertEqual(summary["services"]["b"]["rw_bytes_last"], 3)
        self.assertEqual(summary["host_disk_free_bytes_min"], 80)


if __name__ == "__main__":
    unittest.main()
