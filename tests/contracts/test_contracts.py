"""Contract checks: catalog invariants, status boundaries, fixture schema validation.

Run: python3 -m unittest discover -s tests/contracts   (uses jsonschema if installed for fixtures)
"""
import ast
import json
import re
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2] / 'packages' / 'contracts'
CATALOG = json.loads((ROOT / 'sensor_catalog.json').read_text(encoding='utf-8'))
BY_TYPE = {s['sensor_type']: s for s in CATALOG['sensors']}


def status(sensor_type, value):
    r = BY_TYPE[sensor_type]['status_rule']
    if (r['critical_below'] is not None and value < r['critical_below']) or        (r['critical_above'] is not None and value > r['critical_above']):
        return 'critical'
    if (r['normal_min'] is not None and value < r['normal_min']) or        (r['normal_max'] is not None and value > r['normal_max']):
        return 'warning'
    return 'normal'


class CatalogTest(unittest.TestCase):
    def test_ten_sensors_and_111_streams(self):
        self.assertEqual(len(BY_TYPE), 10)
        zone = [s for s in CATALOG['sensors'] if s['scope'] == 'zone']
        self.assertEqual(len(zone) * 12 + 3, 111)

    def test_rate(self):
        rate = sum((12 if s['scope'] == 'zone' else 3) / s['period_s'] for s in CATALOG['sensors'])
        self.assertAlmostEqual(rate, 16.7, places=1)

    def test_water_level_is_greenhouse_scope(self):
        self.assertEqual(BY_TYPE['water_level']['scope'], 'greenhouse')

    def test_temperature_boundaries(self):
        cases = {9.9: 'critical', 10: 'warning', 14.9: 'warning', 15: 'normal',
                 35: 'normal', 35.1: 'warning', 40: 'warning', 40.1: 'critical'}
        for v, exp in cases.items():
            self.assertEqual(status('temperature', v), exp, v)

    def test_humidity_and_soil_moisture_critical_high_not_warning(self):
        self.assertEqual(status('humidity', 91), 'critical')
        self.assertEqual(status('humidity', 85), 'warning')
        self.assertEqual(status('soil_moisture', 95), 'critical')

    def test_timezone_is_iana(self):
        from zoneinfo import ZoneInfo
        ZoneInfo(CATALOG['topology']['timezone'])  # ném lỗi nếu không phải tên IANA hợp lệ
        self.assertEqual(CATALOG['catalog_version'], '1.1.0')

    def test_stale_after(self):
        self.assertEqual(BY_TYPE['water_flow']['stale_after_s'], 15)
        self.assertEqual(BY_TYPE['soil_ph']['stale_after_s'], 180)

    def test_core_generated_catalog_has_no_drift(self):
        path = ROOT.parents[1] / 'services/core-operations/config/sensor_catalog.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        assignment = next(
            node for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == 'SENSOR_CATALOG'
                    for target in node.targets)
        )
        self.assertEqual(ast.literal_eval(assignment.value), CATALOG)


class FixtureTest(unittest.TestCase):
    def test_sensor_fixtures(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest('jsonschema not installed')
        schema = json.loads((ROOT / 'schemas' / 'sensor_event.v1.schema.json').read_text(encoding='utf-8'))
        fixtures = json.loads((ROOT / 'fixtures' / 'sensor_events.json').read_text(encoding='utf-8'))
        for f in fixtures:
            errors = list(jsonschema.Draft202012Validator(schema).iter_errors(f['event']))
            self.assertEqual(not errors, f['expect'] == 'valid', f['id'])


class EnvelopeAndPumpFixtureTest(unittest.TestCase):
    """raw_envelope.v1 (Kafka record) và ba schema bơm: command, state (chỉ on/off), result."""

    def _check(self, schema_name, fixtures, field):
        try:
            import jsonschema
        except ImportError:
            self.skipTest('jsonschema not installed')
        schema = json.loads((ROOT / 'schemas' / schema_name).read_text(encoding='utf-8'))
        validator = jsonschema.Draft202012Validator(schema)
        for f in fixtures:
            errors = list(validator.iter_errors(f[field]))
            self.assertEqual(not errors, f['expect'] == 'valid', f'{schema_name}: {f["id"]}')

    def test_raw_envelope_fixtures(self):
        fixtures = json.loads((ROOT / 'fixtures' / 'raw_envelopes.json').read_text(encoding='utf-8'))
        self._check('raw_envelope.v1.schema.json', fixtures, 'envelope')

    def test_ground_truth_fixtures(self):
        fixtures = json.loads((ROOT / 'fixtures' / 'ground_truth.json').read_text(encoding='utf-8'))
        self._check('ground_truth.v1.schema.json', fixtures, 'event')
        schema = json.loads((ROOT / 'schemas' / 'ground_truth.v1.schema.json').read_text(encoding='utf-8'))
        # Tên luật trong expected phải là rule của alert.v1 (trừ các tầng không phải cảnh báo).
        alert_rules = set(json.loads((ROOT / 'schemas' / 'alert.v1.schema.json').read_text(encoding='utf-8'))
                          ['properties']['rule']['enum'])
        layers = {'zscore', 'dedup', 'late_within_watermark', 'late_beyond_watermark'}
        for item in schema['properties']['expected']['items']['enum']:
            if not item.startswith('invalid:') and item not in layers:
                self.assertIn(item, alert_rules)

    def test_alert_schema_is_valid(self):
        try:
            import jsonschema
        except ImportError:
            self.skipTest('jsonschema not installed')
        schema = json.loads((ROOT / 'schemas' / 'alert.v1.schema.json').read_text(encoding='utf-8'))
        jsonschema.Draft202012Validator.check_schema(schema)
        self.assertEqual(set(schema['properties']['rule']['enum']),
                         {'threshold', 'out_of_range', 'stuck_sensor', 'device_silent', 'pump_no_flow', 'leak'})

    def test_pump_message_fixtures(self):
        messages = json.loads((ROOT / 'fixtures' / 'pump_messages.json').read_text(encoding='utf-8'))
        self.assertEqual(set(messages), {'pump_command.v1', 'pump_state.v1', 'pump_command_result.v1'})
        for schema_id, fixtures in messages.items():
            self._check(f'{schema_id}.schema.json', fixtures, 'event')


class StorageContractTest(unittest.TestCase):
    def test_cql_schema_tables(self):
        cql = (ROOT / 'cql' / 'schema.cql').read_text(encoding='utf-8')
        required_tables = [
            'sensor_readings',
            'sensor_agg_1m',
            'alerts',
            'sensor_daily_stats',
            'soil_moisture_forecast'
        ]
        for tbl in required_tables:
            self.assertIn(f'CREATE TABLE IF NOT EXISTS iot.{tbl}', cql, f"Missing table {tbl}")
        # Verify message_id is in sensor_readings PRIMARY KEY for idempotent upsert
        self.assertIn('PRIMARY KEY ((greenhouse_id, zone_id, sensor_type, day), event_time, message_id)', cql)
        self.assertIn('  source text,', cql)
        self.assertIn(f"zone_id = '{CATALOG['topology']['greenhouse_scope_key']}'", cql)

    def test_daily_stats_columns_match_migrations(self):
        # Keyspace cũ chỉ có cột mới qua migration: mọi cột thêm sau 1.1.0 phải có ADD IF NOT EXISTS tương ứng.
        import re
        cql = (ROOT / 'cql' / 'schema.cql').read_text(encoding='utf-8')
        body = re.search(r"CREATE TABLE IF NOT EXISTS iot\.sensor_daily_stats \((.*?)PRIMARY KEY", cql, re.S).group(1)
        columns = {line.strip().split()[0] for line in body.splitlines() if line.strip() and not line.strip().startswith('--')}
        added = {'first_event', 'last_event', 'is_partial', 'computed_at'}
        self.assertLessEqual(added, columns)
        migrations = sorted((ROOT / 'cql' / 'migrations').glob('*.cql'))
        self.assertTrue(migrations)
        text = '\n'.join(m.read_text(encoding='utf-8') for m in migrations)
        for column in added:
            self.assertRegex(text, rf"ADD IF NOT EXISTS \([^)]*\b{column}\b", column)
        self.assertNotRegex(text, r"(?i)\bDROP\b|\bTRUNCATE\b")
        self.assertIn('default_time_to_live = 34560000', cql)

    def test_single_cql_copy(self):
        # Nguồn chuẩn duy nhất: không giữ bản chép tay ở bigdata/storage (ADR-0002).
        self.assertEqual(list((ROOT.parents[1] / 'bigdata' / 'storage').rglob('*.cql')), [])

    def test_redis_keys_contract(self):
        redis_keys = json.loads((ROOT / 'redis_keys.json').read_text(encoding='utf-8'))
        patterns = [k['pattern'] for k in redis_keys['keys']]
        self.assertIn('gh:{gh}:z:{zone}:latest:{sensor_type}', patterns)
        self.assertIn('gh:{gh}:water_level:latest', patterns)
        self.assertIn('cmd:{command_id}', patterns)
        self.assertIn('pipeline:metrics:latest', patterns)
        by_pattern = {k['pattern']: k for k in redis_keys['keys']}
        self.assertEqual(by_pattern['gh:{gh}:z:{zone}:actuator:pump:state']['fields']['state'], 'on | off')
        self.assertEqual(by_pattern['gh:{gh}:z:{zone}:pump:control']['fields']['actor'], 'user | schedule | auto')
        self.assertLessEqual({'updated_at', 'window_s', 'ingest_rate_1m', 'p95_latency_ms', 'spark_lag_events', 'queries'},
                             set(by_pattern['pipeline:metrics:latest']['fields']))
        latest_fields = set(by_pattern['gh:{gh}:z:{zone}:latest:{sensor_type}']['fields'])
        self.assertEqual(latest_fields, set(by_pattern['gh:{gh}:water_level:latest']['fields']))

    def test_lake_contract(self):
        import re
        lake = json.loads((ROOT / 'lake.json').read_text(encoding='utf-8'))
        repo = ROOT.parents[1]
        # hdfs_init tạo đúng các thư mục của layout.
        init = (repo / 'infra/hadoop/init-lake.sh').read_text(encoding='utf-8')
        layout = re.search(r'^LAYOUT=\(([^)]*)\)', init, re.M).group(1).split()
        self.assertEqual(layout, list(lake['layout']))
        bronze = lake['datasets']['bronze/sensor_readings']
        names = [c['name'] for c in bronze['columns']]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names[-len(bronze['partition_by']):], bronze['partition_by'])
        self.assertLessEqual(set(bronze['row_identity']), set(names))
        self.assertTrue(all(not c['nullable'] for c in bronze['columns'] if c['name'] in bronze['row_identity']))
        # Spark ghi đúng thứ tự cột của contract (transforms.py import pyspark nên đọc bằng ast).
        tree = ast.parse((repo / 'bigdata/spark/common/transforms.py').read_text(encoding='utf-8'))
        spark_columns = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                             and any(getattr(t, 'id', None) == 'BRONZE_COLUMNS' for t in node.targets))
        self.assertEqual(list(spark_columns), names)
        # Silver: B0 ghi đúng thứ tự cột, partition ở cuối, định danh là thiết bị + lần khởi động + message_id.
        silver = lake['datasets']['silver/sensor_readings']
        silver_names = [c['name'] for c in silver['columns']]
        self.assertEqual(silver_names[-len(silver['partition_by']):], silver['partition_by'])
        self.assertEqual(silver['row_identity'], ['device_id', 'boot_id', 'message_id'])
        identity = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                        and any(getattr(t, 'id', None) == 'EVENT_IDENTITY' for t in node.targets))
        self.assertEqual(list(identity), silver['row_identity'])
        tree = ast.parse((repo / 'bigdata/spark/batch/compact_and_clean.py').read_text(encoding='utf-8'))
        b0_columns = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                          and any(getattr(t, 'id', None) == 'SILVER_COLUMNS' for t in node.targets))
        self.assertEqual(list(b0_columns), silver_names)
        # Q6: cột của hai dataset archive khớp Spark; danh sách lỗi khớp enum của ground_truth.v1.
        for dataset, constant in (('bronze/ground_truth', 'GROUND_TRUTH_COLUMNS'),
                                  ('bronze/irrigation_events', 'IRRIGATION_COLUMNS')):
            spec = lake['datasets'][dataset]
            names_q6 = [c['name'] for c in spec['columns']]
            self.assertEqual(names_q6[-len(spec['partition_by']):], spec['partition_by'], dataset)
            self.assertEqual(spec['row_identity'], ['kafka_topic', 'kafka_partition', 'kafka_offset'])
            self.assertEqual(names_q6, self._spark_constant(repo, constant), dataset)
        # B2: cột gold khớp hằng của correlation_anomaly.py; hourly_features mở rộng theo catalog.
        b2 = self._module_constants(repo / 'bigdata/spark/batch/correlation_anomaly.py')
        catalog = json.loads((ROOT / 'sensor_catalog.json').read_text(encoding='utf-8'))
        hourly = lake['datasets']['gold/hourly_features']
        stats = [s['stat'] for s in hourly['per_sensor_columns']['stats']]
        self.assertEqual(stats, list(b2['HOURLY_STATS']))
        expanded = []
        for column in hourly['columns']:
            if column['name'] == '{sensor_type}_{stat}':
                expanded += [f"{s['sensor_type']}_{stat}" for s in catalog['sensors'] for stat in stats]
            else:
                expanded.append(column['name'])
        self.assertEqual(expanded, list(b2['HOURLY_KEY_COLUMNS'])
                         + [f"{s['sensor_type']}_{stat}" for s in catalog['sensors'] for stat in b2['HOURLY_STATS']]
                         + list(b2['HOURLY_TAIL_COLUMNS']))
        for dataset, constant in (('gold/correlation', 'CORRELATION_COLUMNS'), ('gold/anomalies', 'ANOMALY_COLUMNS'),
                                  ('gold/anomaly_evaluation', 'EVALUATION_COLUMNS')):
            spec = lake['datasets'][dataset]
            self.assertEqual([c['name'] for c in spec['columns']], list(b2[constant]), dataset)
        for dataset in ('gold/hourly_features', 'gold/correlation', 'gold/anomalies', 'gold/anomaly_evaluation'):
            spec = lake['datasets'][dataset]
            self.assertEqual(spec['partition_by'], ['day'], dataset)
            self.assertEqual(spec['columns'][-1]['name'], 'day', dataset)
            self.assertEqual(spec['path'], '{lake_uri}/' + dataset)
        self.assertEqual(list(lake['datasets']['gold/anomalies']['methods']), list(b2['POINT_METHODS']) + ['kmeans'])
        # B3: gold/features_5m mở rộng theo catalog; cột dự báo khớp hằng của train_soil_moisture.py.
        b3 = self._module_constants(repo / 'bigdata/spark/batch/train_soil_moisture.py')
        f5 = lake['datasets']['gold/features_5m']
        f5_stats = [s['stat'] for s in f5['per_sensor_columns']['stats']]
        self.assertEqual(f5_stats, list(b3['FEATURES_5M_STATS']))
        expanded = []
        for column in f5['columns']:
            if column['name'] == '{sensor_type}_{stat}':
                expanded += [f"{s['sensor_type']}_{stat}" for s in catalog['sensors'] for stat in f5_stats]
            else:
                expanded.append(column['name'])
        self.assertEqual(expanded, list(b3['FEATURES_5M_KEY_COLUMNS'])
                         + [f"{s['sensor_type']}_{stat}" for s in catalog['sensors'] for stat in f5_stats]
                         + list(b3['FEATURES_5M_TAIL_COLUMNS']))
        self.assertEqual((f5['partition_by'], f5['columns'][-1]['name'], f5['path']),
                         (['day'], 'day', '{lake_uri}/gold/features_5m'))
        models = lake['datasets']['models/soil_moisture/{version}']
        self.assertEqual([c['name'] for c in models['prediction_columns']], list(b3['PREDICTION_COLUMNS']))
        self.assertEqual(set(models['layout']) - {'predictions', 'report.json'}, set(b3['TRAINED_MODELS']))
        self.assertTrue(models['path'].startswith('{lake_uri}/models/'))
        # Backfill: bên sinh (greenhouse_sim) và bên nạp (Spark) dùng đúng quy ước topic và run_id của contract.
        backfill = lake['datasets']['backfills/{run_id}']
        sys.path.insert(0, str(repo / 'bigdata' / 'simulator'))
        from greenhouse_sim import backfill as generator
        expected_topics = {k: v.replace('{run_id}', 'bf-x') for k, v in backfill['topics'].items()}
        self.assertEqual(generator.topics('bf-x'), expected_topics)
        sys.path.insert(0, str(repo / 'bigdata' / 'spark'))
        from batch import backfill_ingest  # chỉ import pyspark bên trong hàm
        self.assertEqual(backfill_ingest.topics('bf-x'), expected_topics)
        self.assertEqual(backfill['run_id'].split(' ')[0], '^' + generator.RUN_ID_RE.pattern.strip('^$') + '$')
        gt_schema = json.loads((ROOT / 'schemas' / 'ground_truth.v1.schema.json').read_text(encoding='utf-8'))
        self.assertEqual(self._spark_constant(repo, 'GROUND_TRUTH_FAULTS'), gt_schema['properties']['fault']['enum'])
        self.assertEqual(self._spark_constant(repo, 'GROUND_TRUTH_PHASES'), gt_schema['properties']['phase']['enum'])
        # Compose dùng cùng LAKE_URI mặc định và chủ thư mục (Q1 và spark_batch).
        compose = (repo / 'compose.yaml').read_text(encoding='utf-8')
        # Một chỗ khai báo (anchor lake-env), dùng chung cho spark_bronze và spark_batch. Giá trị cố định, không đọc từ
        # .env: lake cloud chỉ đến từ overlay infra/compose/cloud-lake.yaml (CLOUD=lake).
        self.assertEqual(compose.count('LAKE_URI: %s\n' % lake['default_lake_uri']), 1)
        self.assertNotIn('${LAKE_URI', compose)
        self.assertEqual(len(re.findall(r'<<: \[[^\]]*\*lake-env[^\]]*\]', compose)), 2)
        self.assertIn('LAKE_OWNER: %s' % lake['owner'], compose)
        self.assertEqual(compose.count('HADOOP_USER_NAME: %s' % lake['owner']), 2)

    @staticmethod
    def _module_constants(path):
        """Các hằng tuple khai báo trực tiếp ở đầu một module (đọc bằng ast, không import)."""
        constants = {}
        for node in ast.parse(path.read_text(encoding='utf-8')).body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                try:
                    constants[node.targets[0].id] = ast.literal_eval(node.value)
                except ValueError:
                    continue
        return constants

    @staticmethod
    def _spark_constant(repo, name):
        """Giá trị một hằng tuple trong transforms.py (đọc bằng ast vì file import pyspark). Biểu thức `A + (...)` được
        cộng từ các hằng đã gặp trước đó."""
        tree = ast.parse((repo / 'bigdata/spark/common/transforms.py').read_text(encoding='utf-8'))
        known = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                value = node.value
                try:
                    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
                        left = known[value.left.id] if isinstance(value.left, ast.Name) else ast.literal_eval(value.left)
                        known[node.targets[0].id] = tuple(left) + tuple(ast.literal_eval(value.right))
                    else:
                        known[node.targets[0].id] = ast.literal_eval(value)
                except (ValueError, KeyError, AttributeError):
                    continue
        return list(known[name])

    def test_openapi_contract_endpoints(self):
        api_text = (ROOT / 'openapi' / 'bigdata-api.yaml').read_text(encoding='utf-8')
        required_paths = [
            '/bigdata/catalog:',
            '/bigdata/zones:',
            '/bigdata/zones/{gh}/{zone}/latest:',
            '/bigdata/readings:',
            '/bigdata/aggregates:',
            '/bigdata/alerts:',
            '/bigdata/daily-stats:',
            '/bigdata/pipeline/metrics:',
            '/bigdata/zones/{gh}/{zone}/pump:',
            '/bigdata/zones/{gh}/{zone}/pump/{action}:',
            '/bigdata/commands/{command_id}:'
        ]
        for p in required_paths:
            self.assertIn(p, api_text, f"Missing path {p}")
        self.assertIn('name: Idempotency-Key', api_text)

    def test_openapi_zone_pump_reports_control_mode(self):
        # Đọc dạng văn bản như test trên: job contracts của CI không cài pyyaml.
        api_text = (ROOT / 'openapi' / 'bigdata-api.yaml').read_text(encoding='utf-8')
        start = api_text.index('  /bigdata/zones/{gh}/{zone}/pump:\n')
        block = api_text[start:api_text.index('  /bigdata/zones/{gh}/{zone}/pump/{action}:\n')]
        mode = re.search(r'^( +)mode:\n((?:\1 .*\n)+)', block, re.M)
        self.assertIsNotNone(mode, 'GET …/pump thiếu trường mode')
        self.assertIn('enum: [core, local]', mode.group(2))
        self.assertNotIn('nullable', mode.group(2))  # luôn có giá trị, kể cả khi thiết bị chưa xác nhận lần nào


if __name__ == '__main__':
    unittest.main()
