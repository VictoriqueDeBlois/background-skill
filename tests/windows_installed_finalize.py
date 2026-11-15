"""Export one sanitized summary without modifying project documents or Git."""
import argparse
import json
import math
import os
from pathlib import Path

PROOFS = ('computation_verified', 'queue_cli_exit_zero', 'followup_started',
          'followup_completed', 'hidden_background_acceptance',
          'receipt_and_ack_verified', 'identity_settings_verified',
          'installed_files_verified')


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def render(config, report):
    if (report.get('final') is not True or report.get('state') not in ('passed', 'failed')
            or any(report.get(key) != config[key] for key in ('marker', 'thread_id'))):
        raise ValueError('Only this run\'s independently finalized report may be published')
    passed = report['state'] == 'passed'
    if passed and not all(report.get(key) is True for key in PROOFS):
        raise ValueError('A passed report is missing required evidence')
    if report.get('close_to_reopen_validated') is not False:
        raise ValueError('This acceptance cannot certify close-to-reopen UI behavior')
    if passed:
        times = report['turn_times']
        if (not all(number(value) for value in (config['created_at_epoch'], config['expires_at_epoch'],
                                                times['task_started'], times['task_complete']))
                or not config['created_at_epoch'] <= times['task_started'] <= times['task_complete'] <= config['expires_at_epoch']):
            raise ValueError('Final turn timestamps do not belong to this run')
        coverage = report.get('coverage', {})
        count, first, last = (coverage.get(key) for key in ('samples', 'first_seq', 'last_seq'))
        gap, hidden = (coverage.get(key) for key in ('maximum_mono_gap', 'hidden_seconds_before_computation'))
        first_epoch, last_epoch, first_mono, last_mono = (coverage.get(key) for key in
            ('first_epoch', 'last_epoch', 'first_mono', 'last_mono'))
        if (not number(config['hidden_seconds']) or config['hidden_seconds'] < 180
                or not all(type(value) is int for value in (count, first, last))
                or first < 1 or count != last - first + 1
                or not number(gap) or not 0 < gap <= 3
                or not number(hidden) or hidden < config['hidden_seconds']
                or not all(number(value) for value in (first_epoch, last_epoch, first_mono, last_mono))
                or not config['created_at_epoch'] <= first_epoch <= times['task_started'] <= times['task_complete'] <= last_epoch
                or last_mono - first_mono < hidden
                or count < math.ceil((last_mono - first_mono) / gap) + 1):
            raise ValueError('Passed report lacks bounded continuous 180-second sampling evidence')
    rows = '\n'.join('| ' + name + ' | ' + ('已证实' if report.get(key) is True else '未证实') + ' |'
                     for name, key in (
                         ('安装文件保持一致', 'installed_files_verified'),
                         ('原进程身份及完整设置保持', 'identity_settings_verified'),
                         ('单次后台计算与结果', 'computation_verified'),
                         ('官方 queue CLI 返回 0', 'queue_cli_exit_zero'),
                         ('精确续接 turn 自动开始', 'followup_started'),
                         ('同一 turn 正常完成', 'followup_completed'),
                         ('连续隐藏样本覆盖验收区间', 'hidden_background_acceptance'),
                         ('结果回执及通知 ack', 'receipt_and_ack_verified')))
    coverage = report.get('coverage', {})
    conclusion = ('精确续接 turn 的正常完成已由独立只读观察器记录。' if report.get('followup_completed') is True
                  else '独立只读观察器已收尾，精确续接 turn 的正常完成尚未证实。')
    return ('# 已安装 Windows skill 验收\n\n'
            f"状态：**{'通过（限定隐藏区间）' if passed else '失败或证据不足'}**。"
            + conclusion + '本摘要不依赖续接模型提前自报 completed。\n\n'
            f"安装版本：2.3.0；源提交：`{config['install']['source_commit']}`；"
            f"核验文件：{len(config['install']['files'])}；更新 UTC：{report.get('updated_at', 'unknown')}。\n\n"
            '| 项目 | 结果 |\n| --- | --- |\n' + rows + '\n\n'
            f"初始状态：`{config['initial_state']}`；隐藏门槛：{config['hidden_seconds']} 秒；"
            f"覆盖样本数：{coverage.get('samples', '未确认')}；"
            f"最大单调时间间隔：{coverage.get('maximum_mono_gap', '未确认')} 秒。\n\n"
            '本次只验证已隐藏原 App 的持续运行区间，不验证新的关闭或重开动作。'
            '**严格 close→reopen UI 验收未执行**；未加载聊天、长期空闲、其他版本及 App/server/系统重启仍不保证。\n\n'
            '完整本机证据位于忽略目录 `test-runs/windows-installed-skill-20261116-001/`，'
            '其中 `report.json`、`result.md`、OS 样本、回执与 job 记录可独立复查。'
            '公开记录不包含聊天原文、线程标识或完整权限/日志。'
            '旧阶段的单次测试与失败报告未改写。\n')


def publish(config, report):
    content = render(config, report)
    target = Path(config['output']) / 'public-record.md'
    # Exclusive creation preserves any earlier output or user annotation.
    with target.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    return {'exported': True, 'record': str(target)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    report = json.loads((Path(config['output']) / 'report.json').read_text(encoding='utf-8'))
    print(json.dumps(publish(config, report), ensure_ascii=False))


if __name__ == '__main__':
    main()
