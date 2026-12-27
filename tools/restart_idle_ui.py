"""Reload changed UI code only when project services have no running jobs."""
import argparse
import json
import psutil
from launch_ui import project_service, launch, ROOT, restart_blockers


def main():
    parser = argparse.ArgumentParser()
    parser.parse_args()
    from pyteck.respecth.cache_maintenance import busy_reasons
    if reasons:=busy_reasons(ROOT):
        raise RuntimeError('Active jobs; refusing restart: '+'; '.join(reasons))
    services = [psutil.Process(pid) for port in (8502,8503) if (pid:=project_service(port))]
    for service in services:
        if reasons:=restart_blockers(service.pid):
            raise RuntimeError('Active jobs; refusing restart: '+'; '.join(reasons))
        if service.children(recursive=True):
            raise RuntimeError(f'PID {service.pid} has active child jobs; refusing restart')
        for lock in (ROOT/'results').rglob('run.lock'):
            owner = json.loads(lock.read_text(encoding='utf-8'))
            if owner.get('pid')==service.pid:
                raise RuntimeError(f'Run lock belongs to this service: {lock}; refusing restart')
    for service in services:
        service.terminate()
        service.wait(timeout=10)
    print(json.dumps(launch(8502,no_browser=True),ensure_ascii=False))


if __name__=='__main__':
    main()
