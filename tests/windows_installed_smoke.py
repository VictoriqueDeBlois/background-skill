#!/usr/bin/env python3
"""Single installed-skill acceptance instrumentation, never a queue sender.

Only the separately invoked, installed bgjob.py may execute official queue.
This tool samples native windows, gates one harmless computation, and observes
the exact resulting turn after the initiating turn has ended. Failure may retire
only this job's local notification through the installed helper; it never sends.
"""
import argparse
import datetime as dt
import hashlib
import importlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import uuid

from windows_installed_sampler import Windows, WindowBoundary, discover_main, observe as native_observe


class Failure(RuntimeError):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return default


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers can briefly deny replacement without FILE_SHARE_DELETE.
        # Retry only sharing/access errors within the existing freshness budget;
        # persistent errors still stop the acceptance rather than hiding gaps.
        deadline = time.monotonic() + 0.5
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError as exc:
                if getattr(exc, 'winerror', None) not in (5, 32, 33) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.025)
    finally:
        temporary.unlink(missing_ok=True)


def installed(config):
    scripts = str(Path(config['helper']).parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    bg = importlib.import_module('bgjob')
    if Path(bg.__file__).resolve() != Path(config['helper']).resolve():
        raise Failure('Imported helper is not the recorded installed helper')
    return bg, bg.windows()


def cancelled(config):
    return Path(config['output'], 'cancel.json').exists()


def cancel(config, reason):
    bg, _ = installed(config)
    with bg.lock(Path(config['output']) / 'harness-control.lock'):
        path = Path(config['output']) / 'cancel.json'
        if not path.exists():
            atomic(path, {'marker': config['marker'], 'at': now(), 'reason': reason})
    # Never hold harness-control.lock while waiting for the helper's send lock.
    # A computation can therefore unwind before retiring its own notification.
    return retire_notification(config, reason)


def verify_job(config, job, settings=True):
    doctor = config['doctor']
    if (job.get('thread_id') != config['thread_id'] or job.get('transport') != 'windows-app-queue'
            or job.get('codex_home') != doctor['codex_home']
            or job.get('identity', {}).get('owner') != doctor['owner']):
        raise Failure('Installed job original identity mismatch')
    if settings:
        for key in ('saved', 'context', 'config_sha256'):
            if key not in job.get('settings', {}) or job['settings'][key] != doctor['settings'][key]:
                raise Failure('Prepare-to-launch persisted settings changed: ' + key)


def retire_notification(config, reason):
    """Local, idempotent retirement, serialized by the helper's notification lock."""
    output, jobdir = Path(config['output']), Path(config['output']) / 'job'
    try:
        job = read(jobdir / 'job.json')
        if not job:
            status = {'notification_retired': False, 'state': 'waiting_job_manifest',
                      'reason': 'Durable harness cancellation blocks a late computation; no job manifest yet'}
        else:
            # A settings drift is a reason to retire this exact job, not a reason
            # to leave its pending notification enabled. Identity must still bind.
            verify_job(config, job, settings=False)
            bg, _ = installed(config)
            result = bg.control_notification(argparse.Namespace(action='cancel-notification',
                    job_dir=str(jobdir), reason='Installed-skill acceptance stopped: ' + reason))
            notification = result['notification']
            status = {'notification_retired': notification.get('state') in ('cancelled', 'acknowledged', 'superseded'),
                      'state': notification.get('state'), 'delivery': notification.get('delivery'),
                      'delivery_at_retirement': notification.get('delivery_at_retirement'),
                      'job_id': job['job_id'], 'message_retracted': False}
    except Exception as exc:
        status = {'notification_retired': False, 'state': 'retirement_failed', 'error': str(exc), 'message_retracted': False}
    status.update(marker=config['marker'], at=now())
    atomic(output / 'notification-retirement.json', status)
    return status


def check_live(config):
    if cancelled(config):
        raise Failure('This acceptance setup was cancelled')
    if time.time() >= config['expires_at_epoch']:
        raise Failure('This acceptance expired; do not re-run or send another message')


def check_install(config):
    root = Path(config['helper']).parents[1]
    for entry in config['install']['files']:
        path = root / entry['path']
        if not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256'].lower():
            raise Failure('Installed skill changed: ' + entry['path'])


def fresh_status(config, value, mono=None):
    mono = time.monotonic() if mono is None else mono
    if not value or value.get('marker') != config['marker'] or not value.get('valid') or not value.get('identity_verified'):
        raise Failure('Native sampler status is unavailable or invalid')
    age = mono - value['mono']
    if not 0 <= age <= config['fresh_seconds']:
        raise Failure('Native sampler status is stale')
    return value


def hidden_ready(config, value, mono=None):
    value = fresh_status(config, value, mono)
    return bool(value.get('hidden') and value.get('hidden_since_mono') is not None
                and value['mono'] - value['hidden_since_mono'] >= config['hidden_seconds'])


def verify_result(config, result, completion=None, job=None):
    if (not result or any(result.get(key) != config[key] for key in ('marker', 'thread_id', 'expires_at_epoch'))
            or type(result.get('runs')) is not int or result['runs'] != 1):
        raise Failure('Result marker/thread/runs/expiry mismatch')
    if any(type(result.get(key)) is not int for key in ('a', 'b', 'c', 'modulus')) or result['modulus'] != 1000003:
        raise Failure('Result integers/modulus invalid')
    if not config['created_at_epoch'] <= result.get('computed_at_epoch', 0) <= config['expires_at_epoch']:
        raise Failure('Result timestamp outside this acceptance')
    if completion is not None and (not job or completion.get('job_id') != job['job_id'] or completion.get('exit_code') != 0):
        raise Failure('Installed helper completion mismatch or failed calculation')
    return (result['a'] * result['b'] + result['c']) % result['modulus']


def verify_receipt(config, receipt, result, job):
    answer = verify_result(config, result)
    if not receipt or any(receipt.get(key) != config[key] for key in ('marker', 'thread_id')):
        raise Failure('Receipt identity mismatch')
    if (type(receipt.get('runs')) is not int or receipt['runs'] != 1 or type(receipt.get('answer')) is not int or receipt['answer'] != answer
            or receipt.get('completion_job_id') != job['job_id']
            or receipt.get('helper_version') != '2.3.0'
            or not config['created_at_epoch'] <= receipt.get('verified_at_epoch', 0) <= config['expires_at_epoch']):
        raise Failure('Receipt result/job/timestamp mismatch')
    return answer


def verify_handling(config, receipt, result, job, notification, times):
    answer = verify_receipt(config, receipt, result, job)
    receipt_time = receipt['verified_at_epoch']
    if not times['task_started'] <= receipt_time <= times['task_complete']:
        raise Failure('Result receipt was not created within the exact matched acceptance turn')
    if not notification or notification.get('state') != 'acknowledged' or notification.get('job_id') != job['job_id']:
        raise Failure('Acceptance result was not acknowledged for this exact job')
    ack_time = epoch(notification['at'])
    if not receipt_time <= ack_time <= times['task_complete']:
        raise Failure('Acknowledgement predates the receipt or falls outside the matched turn')
    return answer


def sample_coverage(config, samples, begin, end):
    if begin > end:
        raise Failure('Reversed coverage interval')
    selected = [row for row in samples if begin - config['max_gap_seconds'] <= row['epoch'] <= end + config['max_gap_seconds']]
    before = [row for row in selected if row['epoch'] <= begin]
    after = [row for row in selected if row['epoch'] >= end]
    if not before or not after:
        raise Failure('Native samples do not bracket the entire execution interval')
    first, last = before[-1]['seq'], after[0]['seq']
    selected = [row for row in selected if first <= row['seq'] <= last]
    if any(row.get('marker') != config['marker'] or not row.get('valid') or not row.get('hidden') or not row.get('identity_verified') for row in selected):
        raise Failure('Execution interval has visible/invalid identity samples')
    gaps = []
    for left, right in zip(selected, selected[1:]):
        gap = right['mono'] - left['mono']
        if right['seq'] != left['seq'] + 1 or not 0 < gap <= config['max_gap_seconds'] or right['epoch'] < left['epoch']:
            raise Failure('Native sample sequence/time coverage is discontinuous')
        gaps.append(gap)
    return {'first_seq': first, 'last_seq': last, 'samples': len(selected), 'maximum_mono_gap': max(gaps, default=0),
            'first_epoch': selected[0]['epoch'], 'last_epoch': selected[-1]['epoch'],
            'first_mono': selected[0]['mono'], 'last_mono': selected[-1]['mono']}


def make_prompt(config):
    out = Path(config['output'])
    return f'''这是用户新授权的一次已安装 Windows Codex App skill 的单次验收。
marker={config['marker']}；thread_id={config['thread_id']}；expires_at_epoch={config['expires_at_epoch']}。
本轮仅验收本次结果，不继续旧任务、不重跑计算、不再入队、不发送任何续接、不调用 App/聊天工具，不等待自己的 turn completed。
读取 UTF-8 文件：{out / 'config.json'}、{out / 'checkpoint.json'}、{out / 'result.json'}、{out / 'job/job.json'}、{out / 'job/completion.json'}。
核验 config/checkpoint/result 的 marker、thread_id、expires_at_epoch 一致，result.runs=1，a/b/c/modulus 都是真实整数且 modulus=1000003，completion.job_id=job.job_id 且 exit_code=0。读取当前 UTC，若过期或任何核验失败则简短报告验收失败，不生成成功回执，禁止重算/重发；若 completion 确属本 job 仍可 ack 退休通知。
按真实整数计算 answer=(a*b+c)%modulus。在 {out / 'receipt.json'} 以独占新建方式写 UTF-8 JSON：marker、thread_id、runs=1、answer（整数）、completion_job_id=job.job_id、verified_at_epoch=当前 Unix UTC、helper_version='2.3.0'。
允许运行且应运行已安装 helper 的 status 和 ack，准确路径：{config['helper']}，job-dir={out / 'job'}。必须先核验并写 receipt，再执行 ack，不要提前 ack；status 可先读。ack reason 写“本次安装验收结果已核对”；不要 recover。ack 只退休通知，不等于当前 turn 已完成。
最后中文简洁报告安装 skill 已由原 App 自动续接并核对结果，给出 marker 和 answer；明确当前 turn completed 将由独立只读观察器在你结束后记录，不能提前宣称完成。提供结果链接：{out / 'result.md'}。不要等待后再回复，也不要改生产代码/安装/权限/模型/旧记录。'''


def prepare(args):
    doctor, install = read(args.doctor), read(args.install_record)
    if not doctor or doctor.get('transport') != 'windows-app-queue' or doctor.get('queue_pending') != 0:
        raise Failure('Fresh installed doctor with no pending queued items required')
    if doctor['version'] != '2.3.0' or Path(args.helper).resolve() != Path(install['target'], 'scripts/bgjob.py').resolve():
        raise Failure('Installed helper/manifest mismatch')
    output = Path(args.output).resolve()
    if output.exists():
        raise Failure('Use a new acceptance output directory')
    if not 180 <= args.hidden_seconds < 480:
        raise Failure('Real acceptance requires at least 180 hidden seconds, below the close-wait limit')
    config = {'schema': 1, 'mode': 'hidden-interval', 'marker': 'WINDOWS_INSTALLED_SKILL_' + uuid.uuid4().hex,
              'thread_id': doctor['thread_id'], 'created_at_epoch': time.time(), 'helper': str(Path(args.helper).resolve()),
              'python': sys.executable, 'output': str(output), 'cwd': doctor['cwd'], 'doctor': doctor, 'install': install,
              'hidden_seconds': args.hidden_seconds, 'max_gap_seconds': 3, 'fresh_seconds': 1.5,
              'sample_seconds': 0.25, 'close_wait_seconds': 480, 'observe_seconds': 720,
              'initial_state': 'unknown', 'close_to_reopen_validated': False}
    config['expires_at_epoch'] = config['created_at_epoch'] + config['observe_seconds']
    bg, win = installed(config)
    check_install(config)
    win.owner_unchanged(doctor['owner'])
    window_api, inspector = Windows(), win.NativeProcessInspector()
    config['main_window'] = discover_main(window_api.enumerate(), doctor['owner']['app']['pid'])
    initial = native_observe(config, window_api, inspector, win.owner_unchanged)
    config['initial_state'] = 'hidden' if initial['hidden'] else 'visible_or_minimized'
    output.mkdir(parents=True)
    atomic(output / 'config.json', config)
    atomic(output / 'checkpoint.json', {key: config[key] for key in ('marker', 'thread_id', 'expires_at_epoch', 'mode', 'initial_state')})
    (output / 'next-task.txt').write_text(make_prompt(config), encoding='utf-8')
    command = [sys.executable, str(Path(__file__).resolve()), 'compute', '--config', str(output / 'config.json')]
    launch = ['launch', '--transport', 'windows-app-queue', '--cwd', config['cwd'], '--thread', config['thread_id'],
              '--workflow', config['marker'], '--job-dir', str(output / 'job'), '--next-file', str(output / 'next-task.txt'),
              '--artifact', str(output / 'result.json'), '--poll-interval', '1', '--wait-timeout', '600',
              '--observe-timeout', '600', '--rpc-timeout', '15', '--', *command]
    atomic(output / 'launch-arguments.json', launch)
    write_report(config, {'state': 'prepared', 'started_at': now(), 'initial_state': config['initial_state']})
    return {'config': str(output / 'config.json'), 'marker': config['marker'], 'initial_state': config['initial_state'],
            'main_window': config['main_window'], 'launch_arguments': str(output / 'launch-arguments.json')}


def load_config(path):
    config = read(path)
    if not config or config.get('schema') != 1 or config.get('mode') != 'hidden-interval':
        raise Failure('Unsupported acceptance configuration')
    return config


def start(args):
    config = load_config(args.config)
    check_live(config)
    check_install(config)
    output = Path(config['output'])
    if (output / 'observers-started.json').exists():
        raise Failure('Observers were already started; do not restart this acceptance')
    bg, win = installed(config)
    processes = []
    try:
        with (output / 'observers-start-claim.json').open('x', encoding='utf-8') as claim:
            json.dump({'marker': config['marker'], 'at': now()}, claim)
            claim.flush()
            os.fsync(claim.fileno())
    except FileExistsError as exc:
        raise Failure('Observer start already attempted; do not duplicate or cancel its active setup') from exc
    except OSError:
        cancel(config, 'Observer start claim could not be persisted')
        raise
    try:
        with (output / 'observer-processes.log').open('ab') as log:
            for action in ('sample', 'observe'):
                proc = subprocess.Popen([config['python'], str(Path(__file__).resolve()), action, '--config', str(Path(args.config).resolve())],
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                        cwd=config['cwd'], **win.hidden_options(detached=True))
                processes.append((action, proc))
            deadline = time.monotonic() + 20
            while not all((output / (name + '-ready.json')).exists() for name, _ in processes):
                if any(proc.poll() is not None for _, proc in processes) or time.monotonic() > deadline:
                    raise Failure('Independent observers failed startup; do not launch the job')
                time.sleep(0.1)
            for name, proc in processes:
                ready = read(output / (name + '-ready.json'))
                if ready != {'marker': config['marker'], 'pid': proc.pid}:
                    raise Failure('Observer startup identity mismatch')
            atomic(output / 'observers-started.json', {'marker': config['marker'], 'at': now(),
                   'pids': {name: proc.pid for name, proc in processes}})
            deadline = time.monotonic() + 10
            while True:
                if any(proc.poll() is not None for _, proc in processes):
                    raise Failure('Independent observer exited during readiness check')
                status = read(output / 'os-status.json')
                running = read(output / 'observer-running.json')
                if status and running:
                    fresh_status(config, status)
                    if running != {'marker': config['marker'], 'pid': processes[1][1].pid}:
                        raise Failure('Running observer identity mismatch')
                    break
                if time.monotonic() > deadline:
                    raise Failure('Independent observers did not become healthy; do not launch job')
                time.sleep(0.1)
    except BaseException as exc:
        cancel(config, str(exc))
        raise
    return read(output / 'observers-started.json')


def wait_start(config, action):
    output = Path(config['output'])
    check_live(config)
    atomic(output / (action + '-ready.json'), {'marker': config['marker'], 'pid': os.getpid()})
    deadline = time.monotonic() + 30
    while not (output / 'observers-started.json').exists():
        check_live(config)
        if time.monotonic() > deadline:
            raise Failure('Observer setup release timed out')
        time.sleep(0.1)


def sample(args):
    config = load_config(args.config)
    _, win = installed(config)
    api, inspector = Windows(), win.NativeProcessInspector()
    output = Path(config['output'])
    wait_start(config, 'sample')
    seq, hidden_since, hidden_start_seq, previous = 0, None, None, None
    with (output / 'os-samples.jsonl').open('a', encoding='utf-8', newline='\n') as stream:
        while time.time() < config['expires_at_epoch'] + 5 and not (output / 'stop-sampler.json').exists() and not cancelled(config):
            try:
                state = native_observe(config, api, inspector, win.owner_unchanged)
            except Exception as exc:
                state = {'valid': False, 'hidden': False, 'identity_verified': False, 'error': str(exc)}
            mono, epoch = time.monotonic(), time.time()
            if not state['hidden'] or previous is None or not 0 < mono - previous <= config['max_gap_seconds']:
                hidden_since = mono if state['hidden'] else None
                hidden_start_seq = seq + 1 if state['hidden'] else None
            seq += 1
            value = {**state, 'marker': config['marker'], 'seq': seq, 'mono': mono, 'epoch': epoch,
                     'at': now(), 'hidden_since_mono': hidden_since, 'hidden_start_seq': hidden_start_seq}
            stream.write(json.dumps(value, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
            atomic(output / 'os-status.json', value)
            previous = mono
            time.sleep(config['sample_seconds'])


def compute(args):
    config = load_config(args.config)
    try:
        return compute_body(config)
    except BaseException as exc:
        # bgjob normally notifies even after failed computation. Retire locally
        # before this child exits and before its durable completion can be sent.
        cancel(config, 'Computation failed, cancelled or expired: ' + str(exc))
        raise


def compute_body(config):
    bg, win = installed(config)
    output = Path(config['output'])
    check_live(config)
    deadline = min(config['expires_at_epoch'], time.time() + config['close_wait_seconds'])
    while True:
        check_live(config)
        status = fresh_status(config, read(output / 'os-status.json'))
        if hidden_ready(config, status):
            # Reads and identity verification may be slow: freshness is rechecked afterwards.
            check_install(config)
            win.owner_unchanged(config['doctor']['owner'])
            current = fresh_status(config, read(output / 'os-status.json'))
            if hidden_ready(config, current):
                break
        if time.time() >= deadline:
            raise Failure('No independently sampled 180-second hidden interval before deadline')
        time.sleep(0.25)
    with bg.lock(output / 'harness-control.lock'):
        check_live(config)
        win.owner_unchanged(config['doctor']['owner'])
        current = fresh_status(config, read(output / 'os-status.json'))
        if not hidden_ready(config, current):
            raise Failure('Hidden interval changed before the computation claim')
        claim_path = output / 'compute-claim.json'
        with claim_path.open('x', encoding='utf-8') as stream:
            json.dump({'marker': config['marker'], 'runs': 1, 'at': now()}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        check_live(config)
        final_status = fresh_status(config, read(output / 'os-status.json'))
        if not hidden_ready(config, final_status) or final_status['hidden_start_seq'] != current['hidden_start_seq']:
            raise Failure('Hidden interval changed after the computation claim')
        values = {'marker': config['marker'], 'thread_id': config['thread_id'], 'expires_at_epoch': config['expires_at_epoch'],
                  'runs': 1, 'a': secrets.randbelow(10**12), 'b': secrets.randbelow(10**12),
                  'c': secrets.randbelow(10**12), 'modulus': 1000003,
                  'computed_at_epoch': time.time(), 'computed_at': now(), 'gate_seq': final_status['seq'],
                  'hidden_start_seq': final_status['hidden_start_seq'], 'hidden_since_mono': final_status['hidden_since_mono']}
        atomic(output / 'result.json', values)
    return {'state': 'computed', 'marker': config['marker'], 'runs': 1}


def write_report(config, value):
    output = Path(config['output'])
    report = {**value, 'marker': config['marker'], 'thread_id': config['thread_id'], 'updated_at': now(),
              'close_to_reopen_validated': False, 'initial_state': config['initial_state']}
    atomic(output / 'report.json', report)
    text = ('# 已安装 Windows skill 单次验收\n\n'
            f"- 状态：`{report.get('state')}`\n- marker：`{config['marker']}`\n"
            f"- 初始窗口状态：`{config['initial_state']}`；仅验隐藏区间，不验 close→reopen\n"
            f"- 后台计算：`{report.get('computation_verified', False)}`\n"
            f"- 官方 queue CLI 返回 0：`{report.get('queue_cli_exit_zero', False)}`\n"
            f"- 精确续接 turn 已开始：`{report.get('followup_started', False)}`\n"
            f"- 同一 turn 正常完成：`{report.get('followup_completed', False)}`\n"
            f"- 隐藏区间完整覆盖：`{report.get('hidden_background_acceptance', False)}`\n"
            f"- 结果回执与 ack：`{report.get('receipt_and_ack_verified', False)}`\n"
            f"- 说明：{report.get('error', '等待独立观察；入队成功不代表已启动或完成')}\n")
    (output / 'result.md').write_text(text, encoding='utf-8')
    return report


def finalize_once(config, report):
    """Optional root-owned local report exporter; never a conversation sender."""
    argv = config.get('optional_finalizer')
    if not argv:
        return
    output = Path(config['output'])
    try:
        with (output / 'finalizer-claim.json').open('x', encoding='utf-8') as stream:
            json.dump({'marker': config['marker'], 'at': now()}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        (output / 'finalizer.stdout.log').write_bytes(result.stdout)
        (output / 'finalizer.stderr.log').write_bytes(result.stderr)
        status = {'exit_code': result.returncode, 'at': now(), 'marker': config['marker']}
    except FileExistsError:
        return  # An outcome-unknown exporter is not retried.
    except Exception as exc:
        status = {'error': str(exc), 'at': now(), 'marker': config['marker']}
    try:
        atomic(output / 'finalizer-status.json', status)
    except OSError:
        pass  # The primary final acceptance report is already durable.


def matched_times(raw, turn_id, win):
    _, records = win.history(raw)
    result = {}
    for row in records:
        payload = row['payload']
        if row.get('type') == 'event_msg' and payload.get('turn_id') == turn_id:
            if payload.get('type') in ('task_started', 'task_complete'):
                key = payload['type']
                if key in result:
                    raise Failure('Duplicate matched turn timing record')
                result[key] = dt.datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).timestamp()
    if 'task_complete' in result and result['task_complete'] < result.get('task_started', float('inf')):
        raise Failure('Matched completion predates start')
    return result


def epoch(value):
    parsed = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise Failure('Evidence timestamp has no UTC offset')
    return parsed.timestamp()


def observer(args):
    config = load_config(args.config)
    bg, win = installed(config)
    output, jobdir = Path(config['output']), Path(config['output']) / 'job'
    evidence = output / 'observer-evidence'
    evidence.mkdir(exist_ok=True)
    wait_start(config, 'observe')
    report = {'state': 'observing', 'computation_verified': False, 'followup_started': False, 'followup_completed': False}
    completed_seen = None
    try:
        startup_deadline = time.monotonic() + 10
        while not (output / 'os-status.json').exists():
            check_live(config)
            if time.monotonic() > startup_deadline:
                raise Failure('Native sampler did not publish initial status')
            time.sleep(0.1)
        fresh_status(config, read(output / 'os-status.json'))
        atomic(output / 'observer-running.json', {'marker': config['marker'], 'pid': os.getpid()})
        while True:
            check_live(config)
            check_install(config)
            fresh_status(config, read(output / 'os-status.json'))
            job = read(jobdir / 'job.json')
            if job:
                verify_job(config, job)
                _, raw, _ = win.validate(job)
                report['identity_settings_verified'] = True
                report['installed_files_verified'] = True
                completion, result = read(jobdir / 'completion.json'), read(output / 'result.json')
                if completion:
                    verify_result(config, result, completion, job)
                    report['computation_verified'] = True
                claim = read(jobdir / 'queue-claim.json')
                continuation = read(jobdir / 'continuation.json', {})
                report['queue_cli_exit_zero'] = continuation.get('queue_cli_exit_code') == 0
                if claim:
                    if not completion:
                        raise Failure('Queue claim preceded durable computation completion')
                    completion_epoch, claim_epoch = epoch(completion['ended_at']), epoch(claim['attempted_at'])
                    if not result['computed_at_epoch'] <= completion_epoch <= claim_epoch:
                        raise Failure('Computation/completion/queue claim timestamps are out of order')
                    record = {**claim, **{k: continuation[k] for k in ('queue_cli_exit_code', 'turn_id') if k in continuation}}
                    observation = win.observe(evidence, job, record, raw)
                    report['observation'] = observation
                    report['followup_started'] = bool(observation.get('prompt_verified'))
                    report['followup_completed'] = observation.get('state') == 'followup_completed'
                    if observation.get('state') == 'followup_finished_with_error':
                        raise Failure('Exact queue-triggered acceptance turn did not complete normally')
                    if report['followup_completed']:
                        times = matched_times(raw, observation['turn_id'], win)
                        if not claim_epoch <= times['task_started'] <= times['task_complete']:
                            raise Failure('Queue claim/start/completion timestamps are out of order')
                        if times['task_complete'] > config['expires_at_epoch']:
                            raise Failure('Acceptance turn completed after expiry')
                        receipt = read(output / 'receipt.json')
                        retirement = read(jobdir / 'notification.json')
                        report['answer'] = verify_handling(config, receipt, result, job, retirement, times)
                        report['receipt_and_ack_verified'] = True
                        report['turn_times'] = times
                        report['execution_times'] = {'computed_at': result['computed_at_epoch'],
                                                     'completion_saved_at': completion_epoch, 'queue_claim_at': claim_epoch}
                        completed_seen = completed_seen or time.monotonic()
                        if time.monotonic() - completed_seen >= 5:
                            sample_raw = (output / 'os-samples.jsonl').read_bytes()
                            sample_raw = sample_raw[:sample_raw.rfind(b'\n') + 1]
                            samples = [json.loads(line) for line in sample_raw.splitlines()]
                            # Verify the actual gate accumulated the requested hidden duration.
                            gate = next(row for row in samples if row['seq'] == result['gate_seq'])
                            if not hidden_ready(config, gate, gate['mono']):
                                raise Failure('Computation gate did not prove the required hidden interval')
                            hidden_start = next(row for row in samples if row['seq'] == result['hidden_start_seq'])
                            if (hidden_start['mono'] != gate['hidden_since_mono'] or hidden_start['mono'] != result['hidden_since_mono']
                                    or gate['hidden_start_seq'] != result['hidden_start_seq']):
                                raise Failure('Hidden gate does not reference the original sampled interval')
                            report['coverage'] = sample_coverage(config, samples, hidden_start['epoch'], times['task_complete'])
                            report['coverage']['hidden_seconds_before_computation'] = gate['mono'] - hidden_start['mono']
                            verify_job(config, job)
                            win.validate(job)
                            check_install(config)
                            fresh_status(config, read(output / 'os-status.json'))
                            report['hidden_background_acceptance'] = True
                            if report['queue_cli_exit_zero'] is not True:
                                raise Failure('Turn was observed but official queue CLI successful return is unverified')
                            report['state'] = 'passed'
                            report['final'] = True
                            write_report(config, report)
                            finalize_once(config, report)
                            return report
            report['state'] = 'observing_completed_buffer' if completed_seen else 'observing'
            write_report(config, report)
            time.sleep(1)
    except Exception as exc:
        report.update(state='failed', error=str(exc), hidden_background_acceptance=False, final=True)
        report['notification_retirement'] = cancel(config, 'Observer failed: ' + str(exc))
        write_report(config, report)
        finalize_once(config, report)
        return report
    finally:
        atomic(output / 'stop-sampler.json', {'at': now(), 'marker': config['marker']})


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest='action', required=True)
    prep = commands.add_parser('prepare')
    for name in ('output', 'doctor', 'helper', 'install-record'):
        prep.add_argument('--' + name, required=True)
    prep.add_argument('--hidden-seconds', type=float, default=180)
    for action in ('start', 'sample', 'compute', 'observe', 'inspect', 'cancel'):
        cmd = commands.add_parser(action)
        cmd.add_argument('--config', required=True)
        if action == 'cancel':
            cmd.add_argument('--reason', required=True)
    return root


def main():
    args = parser().parse_args()
    try:
        if args.action == 'prepare':
            result = prepare(args)
        elif args.action == 'start':
            result = start(args)
        elif args.action == 'sample':
            result = sample(args)
        elif args.action == 'compute':
            result = compute(args)
        elif args.action == 'observe':
            result = observer(args)
        elif args.action == 'inspect':
            config = load_config(args.config)
            result = {'report': read(Path(config['output']) / 'report.json'), 'os_status': read(Path(config['output']) / 'os-status.json')}
        else:
            config = load_config(args.config)
            cancel(config, args.reason)
            result = {'cancelled': True}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
