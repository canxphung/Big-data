#!/usr/bin/env python3
"""Build and test an isolated local stack; retain all volumes after teardown."""
import argparse
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-build', action='store_true')
    parser.add_argument('--keep-running', action='store_true')
    args = parser.parse_args()
    run_id = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:8]
    project = 'greenhouse-smoke-' + run_id.lower()
    report_dir = ROOT / 'artifacts' / 'smoke' / run_id
    report_dir.mkdir(parents=True)
    report = {'project': project, 'status': 'FAIL', 'checks': []}
    sensitive = [secrets.token_hex(32), secrets.token_hex(24)]

    with tempfile.TemporaryDirectory(prefix='greenhouse-smoke-') as temp:
        env_file = Path(temp) / '.env'
        env_file.write_text(
            f'JWT_SECRET={sensitive[0]}\nMONGO_USERNAME=smoke\n'
            f'MONGO_PASSWORD={sensitive[1]}\nMONGO_DB=smoke\n'
        )
        # Interpolation must not inherit a user's root .env or enabled profiles.
        env = os.environ.copy()
        for key in ('JWT_SECRET', 'MONGO_USERNAME', 'MONGO_PASSWORD', 'MONGO_DB',
                    'COMPOSE_PROFILES', 'COMPOSE_FILE', 'COMPOSE_ENV_FILES'):
            env.pop(key, None)
        for key in [k for k in env if k.startswith(('KAFKA_', 'REDIS_', 'CASSANDRA_', 'LAKE_'))]:
            del env[key]  # không để project thử ghi vào dịch vụ cloud đặt sẵn trong shell
        compose = ['docker', 'compose', '--project-name', project,
                   '--env-file', str(env_file), '-f', str(ROOT / 'compose.yaml'),
                   '-f', str(ROOT / 'infra/compose/smoke.yaml'), '--profile', 'bigdata']

        def run(*command, capture=True, timeout=120, input_text=None):
            result = subprocess.run(compose + list(command), cwd=ROOT, env=env,
                                    text=True, input=input_text, capture_output=capture,
                                    check=True, timeout=timeout)
            return result.stdout.strip() if capture else ''

        def passed(name):
            report['checks'].append(name)
            print('PASS: ' + name, flush=True)

        def request(base, path, method='GET', data=None, token=None, expected=200):
            headers = {'Content-Type': 'application/json'}
            if token:
                headers['Authorization'] = 'Bearer ' + token
            req = urllib.request.Request(base + path, method=method, headers=headers,
                                         data=json.dumps(data).encode() if data is not None else None)
            try:
                with urllib.request.urlopen(req, timeout=15) as response:
                    code, body = response.status, response.read().decode()
            except urllib.error.HTTPError as error:
                code, body = error.code, error.read().decode()
            if code != expected:
                raise RuntimeError(f'{method} {path}: expected {expected}, received {code}')
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                return body

        def failed_login_remaining(base):
            req = urllib.request.Request(
                base + '/api/v1/user-auth/auth/login', method='POST',
                headers={'Content-Type': 'application/json'},
                data=json.dumps({'email': 'nobody@example.com', 'password': 'wrong-password-1'}).encode())
            try:
                urllib.request.urlopen(req, timeout=15)
            except urllib.error.HTTPError as error:
                return int(error.headers['RateLimit-Remaining'])
            raise RuntimeError('Login with a wrong password succeeded')

        try:
            if not args.no_build:
                run('build', capture=False, timeout=1200)
            run('up', '-d', '--wait', '--wait-timeout', '180', capture=False, timeout=240)
            running = set(run('ps', '--services', '--status', 'running').splitlines())
            expected = {'redis', 'mongodb', 'data_processor', 'user_auth_service', 'api_gateway', 'web'}
            if running != expected:
                raise RuntimeError('Unexpected running services: ' + ', '.join(sorted(running)))
            passed('Six baseline services healthy; AI/cloud excluded')

            gateway = 'http://' + run('port', 'api_gateway', '8000').splitlines()[0]
            web = 'http://' + run('port', 'web', '80').splitlines()[0]
            assert request(gateway, '/health')['status'] == 'healthy'
            assert request(web, '/health') == 'ok'
            assert 'id="root"' in request(web, '/devices')
            passed('Gateway/web health and SPA route fallback')

            auth_path = '/api/v1/user-auth/auth'
            core_path = '/api/v1/core-operations'
            request(gateway, core_path + '/system/info', expected=401)
            credentials = {'email': f'smoke-{uuid.uuid4().hex}@example.com',
                           'password': 'Aa1-' + secrets.token_urlsafe(20)}
            sensitive.append(credentials['password'])
            request(web, auth_path + '/register', 'POST',
                    {**credentials, 'firstName': 'Smoke', 'lastName': 'Test'}, expected=201)
            login = request(web, auth_path + '/login', 'POST', credentials)
            token = login['tokens']['accessToken']
            refresh = login['tokens']['refreshToken']
            sensitive.extend([token, refresh])
            assert request(web, auth_path + '/me', token=token)['email'] == credentials['email']
            health = request(web, core_path + '/health', token=token)
            assert health['status'] == 'healthy' and health['data_source'] == 'bigdata'
            assert health['connections'] == {'data_source': 'bigdata', 'redis': 'ok'}
            snapshot = request(web, core_path + '/sensors/snapshot', token=token)
            expected_sensors = {'temperature', 'humidity', 'light', 'soil_moisture', 'co2',
                                'soil_temperature', 'soil_ph', 'soil_ec', 'water_level', 'water_flow'}
            assert expected_sensors <= snapshot.keys()
            assert all(snapshot[name] is None for name in expected_sensors)
            passed('Big Data snapshot exposes ten nullable sensor slots without cloud credentials')
            assert request(web, core_path + '/system/info', token=token)['name'] == 'Core Operations Service'
            request(web, core_path + '/system/info', token=refresh, expected=401)
            request(web, core_path + '/system/info', token='invalid', expected=401)
            passed('Register/login -> web proxy -> gateway -> auth/core; access token enforced')

            # Lỗ hổng đã khai thác được trước khi sửa: path công khai để đọc nhận cả method ghi,
            # và user tự đăng ký có toàn quyền ghi vào core.
            request(web, core_path + '/system/config', 'PUT', {'path': 'system.x', 'value': 1}, expected=401)
            request(web, core_path + '/control/schedules', 'POST',
                    {'name': 'x', 'days': ['monday'], 'start_time': '03:00', 'duration': 60}, expected=401)
            request(web, core_path + '/control/auto', 'PUT', {'enabled': True}, expected=401)
            request(web, core_path + '/control/schedules')
            request(web, core_path + '/system/config', 'PUT', {'path': 'system.x', 'value': 1},
                    token=token, expected=403)
            request(web, core_path + '/control/system/stop', 'POST', token=token, expected=403)
            request(web, core_path + '/system/config/reset', 'POST', token=token, expected=403)
            passed('Anonymous writes rejected (401); role user cannot write to core (403)')

            admin = {'email': f'admin-{uuid.uuid4().hex}@example.com',
                     'password': 'Aa1-' + secrets.token_urlsafe(20)}
            sensitive.append(admin['password'])
            run('exec', '-T', '-e', 'ADMIN_EMAIL=' + admin['email'], '-e', 'ADMIN_PASSWORD=' + admin['password'],
                'user_auth_service', 'node', 'src/infrastructure/database/create-admin.js')
            admin_login = request(web, auth_path + '/login', 'POST', admin)
            assert admin_login['user']['role'] == 'admin'
            admin_token = admin_login['tokens']['accessToken']
            sensitive.append(admin_token)
            passed('create-admin.js creates an admin that can log in')

            # Rate limit theo IP client thật: request từ IP khác (container) không trừ vào bucket của host.
            host_first = failed_login_remaining(web)
            other_ip = run('exec', '-T', 'data_processor', 'python', '-c', (
                'import json, urllib.error, urllib.request\n'
                'req = urllib.request.Request("http://web/api/v1/user-auth/auth/login", method="POST",'
                ' headers={"Content-Type": "application/json"},'
                ' data=json.dumps({"email": "nobody@example.com", "password": "wrong-password-1"}).encode())\n'
                'try:\n    urllib.request.urlopen(req, timeout=15)\n'
                'except urllib.error.HTTPError as error:\n    print(error.headers["RateLimit-Remaining"])\n'))
            host_second = failed_login_remaining(web)
            assert host_second == host_first - 1, (host_first, other_ip, host_second)
            assert int(other_ip) != host_first - 1, (host_first, other_ip, host_second)
            passed('Login rate limit is keyed per client IP, not shared site-wide')

            assert run('exec', '-T', 'redis', 'redis-cli', '--raw', 'CONFIG', 'GET', 'appendonly').endswith('yes')
            assert run('exec', '-T', 'redis', 'redis-cli', '--raw', 'CONFIG', 'GET', 'appendfsync').endswith('everysec')
            request(web, core_path + '/system/config', 'PUT',
                    {'path': 'system.smoke_run_id', 'value': run_id}, token=admin_token)
            assert run('exec', '-T', 'redis', 'redis-cli', 'TTL', 'core:document_store:v1') == '-1'
            for service in ('redis', 'data_processor'):
                run('up', '-d', '--no-deps', '--force-recreate', '--wait',
                    '--wait-timeout', '90', service, capture=False)
            restored = request(web, core_path + '/system/config?path=system.smoke_run_id', token=token)
            assert restored['value'] == run_id
            passed('Redis AOF and core configuration survive container recreation')

            logs = run('logs', '--no-color')
            if any(value in logs for value in sensitive):
                raise RuntimeError('A credential or token was found in service logs')
            passed('No test passwords/JWTs in service logs')
            report['status'] = 'PASS'
            report['images'] = run('images', '--format', 'json')
        except (AssertionError, RuntimeError, OSError, subprocess.SubprocessError) as error:
            # Do not include HTTP response bodies or command output containing secrets.
            report['error'] = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            print('FAIL: ' + report['error'], flush=True)
            run('ps', capture=False)
            logs = run('logs', '--no-color')
            for value in sensitive:
                logs = logs.replace(value, '[REDACTED]')
            logs = re.sub(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[JWT]', logs)
            (report_dir / 'failure.log').write_text(logs + '\n')
        finally:
            if not args.keep_running:
                run('down', capture=False)
            report['volumes_retained'] = True
            (report_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
            print(f'Evidence: {report_dir / "report.json"}', flush=True)
            print(f'Test project: {project}; volumes retained.', flush=True)

    return 0 if report['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
