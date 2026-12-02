#!/usr/bin/env python3
"""Stand-in Jenkins for a proof of concept of the Zephyr board CI workflow.

It answers only the Jenkins calls the GitHub workflow makes, so the workflow
runs on real GitHub and posts its real comment table and log files. No real
Jenkins job or board is touched.

    python3 poc-jenkins.py --port 8090 --scenario pass|fail|notests [--minutes 3]

pass     every board builds and passes, each with a dummy log.html and build.log
fail     mspm0l2228 does not build (Build FAILURE, Test FAILURE), am62l builds
         but its test fails, mspm33c321a has no tests (NO TESTS, no logs)
notests  every board NO TESTS
Each build request starts a fake parent build that finishes after --minutes.
"""
import argparse
import html
import json
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PARENT = '/job/ZEPHYR_DOCKER/job/Zephyr_Board_CI'
LOCK = threading.Lock()
BUILDS = []          # {number, start, pr, sha, minutes, boards, stopped}
FIRST_NUMBER = 1


BOARDS = [('mspm0g3519', 'MSPM0G3519_Test_Job'), ('mspm0l2228', 'MSPM0L2228_Test_Job'),
          ('mspm33c321a', 'MSPM33C321A_Test_Job'), ('asmam13e230', 'AM13E230_Test_Job'),
          ('am62l', 'AM62L_Test_Job')]
# Per board: (board job result, build result). '' build result: nothing built.
SCENARIOS = {
    'pass':    [('SUCCESS', 'SUCCESS')] * 5,
    'fail':    [('SUCCESS', 'SUCCESS'), ('FAILURE', 'FAILURE'), ('UNSTABLE', ''),
                ('SUCCESS', 'SUCCESS'), ('FAILURE', 'SUCCESS')],
    'notests': [('UNSTABLE', '')] * 5,
}


def load_config(scenario, minutes):
    results = SCENARIOS[scenario]
    return {'minutes': minutes,
            'boards': [{'name': n, 'job': j, 'result': r, 'build': b}
                       for (n, j), (r, b) in zip(BOARDS, results)]}


def dummy_log(name, result, build):
    """A small log page in the spirit of a Robot Framework log.html."""
    ok = result == 'SUCCESS'
    built = build == 'SUCCESS'
    rows = ''.join(
        f'<tr><td>{html.escape(t)}</td><td style="color:{"#1a7f37" if s == "PASS" else "#cf222e"}">{s}</td></tr>'
        for t, s in [('sample.basic.helloworld :: build', 'PASS' if built else 'FAIL'),
                     ('sample.basic.helloworld :: flash', 'NOT RUN' if not built else 'PASS' if ok else 'FAIL'),
                     ('sample.basic.helloworld :: Hello World! on serial',
                      'NOT RUN' if not built else 'PASS' if ok else 'FAIL')])
    return (f'<html><head><title>{html.escape(name)} log (POC)</title></head>'
            f'<body style="font-family:sans-serif"><h2>{html.escape(name)} - Zephyr board tests (POC dummy log)</h2>'
            f'<p>Result: <b>{"PASS" if ok else "FAIL"}</b></p><table border="1" cellpadding="6">'
            f'<tr><th>Test</th><th>Status</th></tr>{rows}</table></body></html>')


def dummy_build_log(name, build):
    """A small build.log in the spirit of twister's."""
    head = (f'===== {name}/sample.basic.helloworld/build.log (POC dummy build log)\n'
            '-- Zephyr version: 4.4.0\n-- Board: ' + name + '\n-- Configuring done\n'
            '[1/120] Building C object zephyr/CMakeFiles/zephyr.dir/lib/os/printk.c.obj\n')
    if build == 'SUCCESS':
        return head + ('[120/120] Linking C executable zephyr/zephyr.elf\n'
                       'Memory region         Used Size  Region Size  %age Used\n'
                       '           FLASH:       18 KB       128 KB     14.06%\n')
    return head + ('[37/120] Building C object CMakeFiles/app.dir/src/main.c.obj\n'
                   'FAILED: CMakeFiles/app.dir/src/main.c.obj\n'
                   'src/main.c:11:9: error: implicit declaration of function \'prinf\'\n'
                   'ninja: build stopped: subcommand failed.\n')


def result_of(build):
    """None while running, else the parent result from the board results."""
    if build['stopped']:
        return 'ABORTED'
    if time.time() < build['start'] + build['minutes'] * 60:
        return None
    results = [b['result'] for b in build['boards']]
    return 'FAILURE' if any(r not in ('SUCCESS', 'UNSTABLE') for r in results) else 'SUCCESS'


class Handler(BaseHTTPRequestHandler):
    scenario = 'fail'
    minutes = 3.0

    def log_message(self, fmt, *args):
        print(time.strftime('%H:%M:%S'), self.command, self.path.split('?')[0])

    def send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else (
            json.dumps(body) if ctype == 'application/json' else body).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def base(self):
        return f'http://{self.headers.get("Host", "127.0.0.1")}'

    def route(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path, query = parsed.path.rstrip('/') or '/', urllib.parse.parse_qs(parsed.query)
        if path == '/crumbIssuer/api/json':
            return self.send(200, {'crumbRequestField': 'Jenkins-Crumb', 'crumb': 'poc'})
        if path == '/queue/api/json':
            return self.send(200, {'items': []})
        if path == '/queue/cancelItem':
            return self.send(200, {})
        if path == PARENT + '/buildWithParameters' and method == 'POST':
            cfg = load_config(self.scenario, self.minutes)
            pr = query.get('PR_NUMBER', [''])[0]
            sha = query.get('PR_HEAD', [''])[0]
            with LOCK:
                number = FIRST_NUMBER + len(BUILDS)
                BUILDS.append({'number': number, 'start': time.time(), 'pr': pr, 'sha': sha,
                               'minutes': float(cfg.get('minutes', 2)),
                               'boards': cfg['boards'], 'stopped': False})
            print(f'  -> build #{number} for PR #{pr} at {sha[:12]}')
            return self.send(201, {})
        if path == PARENT + '/api/json':
            if 'nextBuildNumber' in query.get('tree', [''])[0]:
                return self.send(200, {'nextBuildNumber': FIRST_NUMBER + len(BUILDS)})
            out = []
            for b in reversed(BUILDS):
                res = result_of(b)
                out.append({'number': b['number'], 'building': res is None, 'result': res,
                            'url': f'{self.base()}{PARENT}/{b["number"]}/',
                            'description': f'pr PR#{b["pr"]}@{b["sha"][:12]} {b["sha"]}',
                            'displayName': f'#{b["number"]}-pr{b["pr"]}'})
            return self.send(200, {'builds': out})
        m = re.fullmatch(PARENT + r'/(\d+)/stop', path)
        if m and method == 'POST':
            for b in BUILDS:
                if b['number'] == int(m.group(1)):
                    b['stopped'] = True
            return self.send(200, {})
        m = re.fullmatch(PARENT + r'/(\d+)/consoleText', path)
        if m:
            build = next((b for b in BUILDS if b['number'] == int(m.group(1))), None)
            if build is None:
                return self.send(404, 'no such build', 'text/plain')
            lines = ['Started by the POC stand-in for Jenkins']
            for i, brd in enumerate(build['boards']):
                job, name = brd['job'], brd['name']
                num = build['number'] * 10 + i
                lines.append(f'BOARD_RESULT: {name} {brd["result"]} job=ZEPHYR_DOCKER/{job} build={num} '
                             f'name=#{num}-{name} url={self.base()}/job/ZEPHYR_DOCKER/job/{job}/{num}/ '
                             f'| RESULT: POC')
            lines.append(f'Finished: {result_of(build) or "RUNNING"}')
            return self.send(200, '\n'.join(lines) + '\n', 'text/plain')
        m = re.fullmatch(r'/job/ZEPHYR_DOCKER/job/([^/]+)/(\d+)/api/json', path)
        if m:   # who started this board build: the parent build (board build numbers are parent * 10 + i)
            return self.send(200, {'actions': [{'causes': [{'upstreamProject': 'ZEPHYR_DOCKER/Zephyr_Board_CI',
                                                            'upstreamBuild': int(m.group(2)) // 10}]}]})
        m = re.fullmatch(r'/job/ZEPHYR_DOCKER/job/([^/]+)/(\d+)/artifact/ci-artifacts/'
                         r'(log\.html|build\.log|build-result\.txt)', path)
        if m:
            cfg = load_config(self.scenario, self.minutes)
            brd = next((b for b in cfg['boards'] if b['job'] == m.group(1)), None)
            if not brd or brd['result'] == 'UNSTABLE' or not brd['build']:
                return self.send(404, 'no artifact', 'text/plain')
            if m.group(3) == 'log.html':
                return self.send(200, dummy_log(brd['name'], brd['result'], brd['build']), 'text/html')
            if m.group(3) == 'build.log':
                return self.send(200, dummy_build_log(brd['name'], brd['build']), 'text/plain')
            return self.send(200, brd['build'] + '\n', 'text/plain')
        return self.send(404, {'message': 'not part of the POC stand-in: ' + path})

    def do_GET(self):
        self.route('GET')

    def do_POST(self):
        self.route('POST')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--port', type=int, default=8090)
    ap.add_argument('--bind', default='127.0.0.1', help='127.0.0.1: only the runner on this machine can reach it')
    ap.add_argument('--scenario', default='fail', help='pass, fail or notests')
    ap.add_argument('--minutes', type=float, default=3.0, help='how long each fake build takes')
    args = ap.parse_args()
    if args.scenario not in SCENARIOS:
        ap.error('--scenario must be one of: ' + ', '.join(SCENARIOS))
    Handler.scenario, Handler.minutes = args.scenario, args.minutes
    print(f'POC Jenkins stand-in on http://{args.bind}:{args.port}, scenario {args.scenario}')
    ThreadingHTTPServer((args.bind, args.port), Handler).serve_forever()


if __name__ == '__main__':
    main()
