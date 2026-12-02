#!/usr/bin/env python3
"""Offline Claude Code instruction discovery probe with synthetic input only."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from probe_fixture import initialize, predict
from http.server import BaseHTTPRequestHandler, HTTPServer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--claude', default='claude')
    args = parser.parse_args()
    captured = []

    class Capture(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            try:
                captured.append(json.loads(data))
            except ValueError:
                pass
            self.send_response(400)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"intentional offline probe stop"}}')

        def log_message(self, *_):
            pass

    server = HTTPServer(('127.0.0.1', 0), Capture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    results = []
    try:
        with tempfile.TemporaryDirectory(prefix='rulesdiff-claude-probe-') as temporary:
            root = Path(temporary)
            home = root / 'home'
            home.mkdir()
            config = home / '.claude'
            config.mkdir()
            repo = root / 'repo'
            repo.mkdir()
            child = repo / 'nested'
            child.mkdir()
            environment = {key: os.environ[key] for key in ('PATH', 'TMPDIR', 'SYSTEMROOT') if key in os.environ}
            environment.update(HOME=str(home), CLAUDE_CONFIG_DIR=str(config), ANTHROPIC_BASE_URL=f'http://127.0.0.1:{server.server_port}', ANTHROPIC_API_KEY='offline-synthetic-key', CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1', DISABLE_TELEMETRY='1', DISABLE_ERROR_REPORTING='1')
            initialize(repo, environment)
            version = subprocess.check_output([args.claude, '--version'], env=environment, text=True).strip()
            all_markers = ['ARD_AGENTS_7f832', 'ARD_CLAUDE_7f832', 'ARD_IMPORT_7f832']

            def probe(name, expected):
                predicted, selected = predict(repo, child, environment, 'claude', name, all_markers)
                captured.clear()
                process = subprocess.run([args.claude, '-p', '--tools', '', '--strict-mcp-config', '--setting-sources', 'project,local', '--no-session-persistence', '--disable-slash-commands', 'Reply OK only. Do not call tools.'], cwd=child, env=environment, capture_output=True, text=True, timeout=40)
                requests = [request for request in captured if 'messages' in request]
                if not requests:
                    raise RuntimeError(f'{name}: no messages request captured; stdout: {process.stdout[-1000:]}; stderr: {process.stderr[-1000:]}')
                context = json.dumps({'system': requests[-1].get('system'), 'messages': requests[-1].get('messages')}, ensure_ascii=False)
                observed = sorted((marker for marker in all_markers if marker in context), key=context.index)
                passed = observed == expected == predicted
                results.append({'case': name, 'markers': observed, 'predicted_markers': predicted, 'selected_files': selected, 'passed': passed, 'cli_exit': process.returncode})
                if not passed:
                    raise AssertionError(f'{name}: expected {expected}, got {observed}')

            (repo / 'AGENTS.md').write_text('ARD_AGENTS_7f832\n')
            probe('same_folder_agents_fallback', [all_markers[0]])
            (child / 'CLAUDE.md').write_text('ARD_CLAUDE_7f832\n')
            probe('same_folder_claude_added', [all_markers[1]])
            (child / 'extra.md').write_text('ARD_IMPORT_7f832\n')
            (child / 'CLAUDE.md').write_text('ARD_CLAUDE_7f832\n@extra.md\n')
            probe('relative_import', [all_markers[1], all_markers[2]])
            (child / 'CLAUDE.md').write_text('')
            probe('empty_claude_with_agents', [all_markers[0]])
            (child / 'CLAUDE.md').write_text(' \n\t')
            probe('whitespace_claude_with_agents', [all_markers[0]])
            (child / 'CLAUDE.md').write_text('<!-- synthetic empty comment -->\n')
            probe('comment_claude_with_agents', [all_markers[0]])
            (child / 'CLAUDE.md').write_text('x' * (4 * 1024 * 1024 + 1))
            probe('oversized_claude_with_agents', [all_markers[0]])
            print(json.dumps({'claude_version': version, 'method': 'local HTTP capture; deliberate HTTP 400; no model inference', 'cases': results}, indent=2))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
