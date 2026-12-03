"""Disposable Git fixtures shared by the optional installed-CLI probes."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess


def git(repo, environment, *arguments):
    return subprocess.check_output(
        ['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
         '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', *arguments],
        cwd=repo, env=environment, text=True, stderr=subprocess.PIPE).strip()


def initialize(repo, environment):
    environment.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
    git(repo, environment, 'init', '--quiet')
    (repo / 'nested' / '.keep').write_text('Synthetic fixture directory.\n')


def predict(repo, cwd, environment, engine, name, markers, budget=None):
    git(repo, environment, 'add', '--all')
    git(repo, environment, 'commit', '--quiet', '-m', name)
    executable = Path(__file__).resolve().parents[1] / 'agent-rules-diff'
    command = [str(executable), '--repo', str(repo), '--base', 'HEAD', '--head', 'HEAD',
               '--cwd', cwd.relative_to(repo).as_posix(), '--engine', engine, '--json']
    if budget is not None:
        command += ['--codex-bytes', str(budget)]
    result = subprocess.run(command, env=environment, text=True, capture_output=True, timeout=10)
    if result.returncode:
        raise AssertionError(f'analyzer failed: {result.stderr[-1000:]}')
    report = json.loads(result.stdout)
    rows = report['engines'][engine]['after']['files']
    selected = sorted((row for row in rows if row['status'] in ('loaded', 'partial')), key=lambda row: row['order'])
    sources = []
    for row in selected:
        content = (repo / row.get('source_path', row['path'])).read_bytes()[:row['bytes']]
        assert sha256(content).hexdigest() == row['sha256'], row['path']
        sources.append(content.decode('utf-8', errors='replace'))
    context = '\n'.join(sources)
    predicted = sorted((marker for marker in markers if marker in context), key=context.index)
    return predicted, [{key: row[key] for key in ('path', 'source_path', 'status', 'bytes') if key in row}
                       for row in selected]
