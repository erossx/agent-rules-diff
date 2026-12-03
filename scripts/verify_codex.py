#!/usr/bin/env python3
"""Capture synthetic instruction markers from a real Codex CLI request, offline.

No credentials or user configuration are copied. The local endpoint deliberately
returns HTTP 400: this verifies context assembly, not model instruction-following.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from probe_fixture import git, initialize, predict
from http.server import BaseHTTPRequestHandler, HTTPServer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex', default='codex')
    args = parser.parse_args()
    captured = []

    class Capture(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            captured.append(json.loads(data))
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"error":{"message":"intentional offline probe stop","type":"invalid_request_error"}}')

        def log_message(self, *_):
            pass

    server = HTTPServer(('127.0.0.1', 0), Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = []
    try:
        with tempfile.TemporaryDirectory(prefix='rulesdiff-codex-probe-') as temporary:
            root = Path(temporary)
            home = root / 'codex-home'
            home.mkdir()
            repo = root / 'repo'
            repo.mkdir()
            child = repo / 'nested'
            child.mkdir()
            (home / 'config.toml').write_text(f'''model = "probe"
model_provider = "offline_probe"
[model_providers.offline_probe]
name = "Offline Probe"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
''')
            environment = {key: os.environ[key] for key in ('PATH', 'TMPDIR', 'SYSTEMROOT') if key in os.environ}
            user_home = root / 'home'
            user_home.mkdir()
            environment['HOME'] = str(user_home)
            environment['CODEX_HOME'] = str(home)
            initialize(repo, environment)
            version = subprocess.check_output([args.codex, '--version'], env=environment, text=True).strip()
            all_markers = ['ARD_BEFORE_7f832', 'ARD_AFTER_7f832', 'ARD_CHILD_7f832', 'ARD_OVERRIDE_7f832']

            def probe(name, cwd, expected, config=()):
                predicted, selected = predict(repo, cwd, environment, 'codex', name, all_markers, 64 if name == 'shared_byte_budget' else None)
                captured.clear()
                process = subprocess.run([args.codex, 'exec', '--skip-git-repo-check', '--ephemeral', '--ignore-rules', '--sandbox', 'read-only', '-C', str(cwd), *config, 'Reply OK only. Do not call tools.'], env=environment, capture_output=True, text=True, timeout=40)
                if not captured:
                    raise RuntimeError(f'{name}: no request captured; stderr: {process.stderr[-2000:]}')
                # Inspect model input only, never request headers or environment.
                context = json.dumps(captured[0].get('input', []), ensure_ascii=False)
                observed = sorted((marker for marker in all_markers if marker in context), key=context.index)
                passed = observed == expected == predicted
                if name == 'shared_byte_budget':
                    passed = passed and 'x' * 64 in context and 'x' * 65 not in context
                results.append({'case': name, 'markers': observed, 'predicted_markers': predicted, 'selected_files': selected, 'passed': passed, 'cli_exit': process.returncode})
                if not passed:
                    raise AssertionError(f'{name}: expected {expected}, got {observed}')

            (repo / 'AGENTS.md').write_text('ARD_BEFORE_7f832\n')
            probe('same_folder_before', repo, [all_markers[0]])
            (repo / 'AGENTS.md').write_text('ARD_AFTER_7f832\n')
            probe('same_folder_after', repo, [all_markers[1]])
            (child / 'AGENTS.md').write_text('ARD_CHILD_7f832\n')
            probe('nested_chain', child, [all_markers[1], all_markers[2]])
            (child / 'AGENTS.override.md').write_text('ARD_OVERRIDE_7f832\n')
            probe('nested_override', child, [all_markers[1], all_markers[3]])
            (repo / 'AGENTS.md').write_text('x' * 128 + '\nARD_AFTER_7f832\n')
            probe('shared_byte_budget', child, [], ('-c', 'project_doc_max_bytes=64'))
            if (repo / 'agents.md').exists():
                # Git needs an intermediate name to record a case-only rename
                # reliably on case-insensitive filesystems such as default APFS.
                git(repo, environment, 'mv', 'AGENTS.md', 'case-rename.tmp')
                git(repo, environment, 'mv', 'case-rename.tmp', 'agents.md')
                (repo / 'agents.md').write_text('ARD_BEFORE_7f832\n')
                probe('case_insensitive_name', repo, [all_markers[0]])
            print(json.dumps({'codex_version': version, 'method': 'local HTTP capture; deliberate HTTP 400; no model inference', 'cases': results}, indent=2))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
