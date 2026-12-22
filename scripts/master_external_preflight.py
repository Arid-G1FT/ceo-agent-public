"""Read only project-scoped and public health metadata. Never request secret values."""
import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
RAILWAY = ROOT / '.tools/railway/node_modules/@railway/cli/bin/railway.exe'
PROJECT = json.loads((ROOT / 'evidence/railway-init.json').read_text(encoding='utf-8'))['id']


def command(argv, parse=None):
    try:
        result = subprocess.run(argv, cwd=ROOT, stdout=subprocess.PIPE if parse else subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'operation': list(map(str, argv)), 'error': type(error).__name__}
    record = {'operation': list(map(str, argv)), 'exit': result.returncode}
    if result.returncode:
        diagnostic = result.stderr.lower()
        record['reason'] = next((label for needle, label in [
            (b'unauthorized', 'UNAUTHORIZED'), (b'please login', 'LOGIN_REQUIRED'),
            (b'failed to fetch', 'API_UNREACHABLE'), (b'error sending request', 'API_UNREACHABLE'),
            (b'cannot find the file', 'ENGINE_UNAVAILABLE'),
            (b'failed to connect', 'CONNECTION_FAILED'),
        ] if needle in diagnostic), 'CLI_FAILED')
    elif parse:
        record['metadata'] = parse(result.stdout)
    return record


def health(target):
    url, fields = target
    try:
        with urlopen(url, timeout=10) as response:
            value = json.load(response)
            return {'url': url, 'http': response.status, 'metadata': {k: value.get(k) for k in fields}}
    except HTTPError as error:
        return {'url': url, 'http': error.code}
    except (URLError, TimeoutError, ValueError, OSError) as error:
        return {'url': url, 'error': type(error).__name__}


def main():
    with ThreadPoolExecutor(max_workers=2) as pool:
        endpoints = list(pool.map(health, [
            ('https://ceo-validation.example.invalid/health', ['service', 'status', 'business_data']),
            ('https://ntfy.sh/v1/health', ['healthy']),
        ]))
    railway = [command([RAILWAY, 'whoami'])]
    railway.append(command([RAILWAY, 'service', 'list', '--project', PROJECT, '--environment', 'production', '--json'],
                           lambda data: [{'id': s.get('id'), 'name': s.get('name'), 'status': s.get('status')}
                                         for s in json.loads(data)]))
    docker = shutil.which('docker')
    result = {'review_note': '未经人工抽验', 'railway': railway, 'public_health': endpoints,
              'engine': command([docker, 'version', '--format', '{{.Server.Version}}'],
                                lambda data: data.decode().strip()) if docker else 'CLI_NOT_INSTALLED',
              'python_modules': {name: find_spec(name) is not None for name in ['deerflow', 'psycopg', 'boto3']},
              'config_names_present': {name: name in os.environ for name in [
                  'DEERFLOW_BASE_URL', 'DEER_FLOW_BASE_URL', 'DATABASE_URL', 'PGSERVICE',
                  'AWS_ROLE_ARN', 'AWS_PROFILE', 'S3_BUCKET', 'AWS_ENDPOINT_URL_S3', 'BUCKET',
                  'VAULT_ADDR', 'CEO_AGENT_SECRET_REF', 'CEO_AGENT_NTFY_TOPIC']}}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
