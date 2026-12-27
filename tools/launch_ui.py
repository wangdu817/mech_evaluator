"""Discover the controlled workspace and launch its loopback client."""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection, HTTPException
import webbrowser

ROOT=Path(__file__).resolve().parents[1]
APP=ROOT/'src/pyteck/respecth/app.py'
SOURCE=ROOT/'src'
# Pin both this interpreter and all spawned workers to the launcher's own tree.
sys.path.insert(0,str(SOURCE))
os.environ['PYTHONPATH']=str(SOURCE)+os.pathsep+os.environ.get('PYTHONPATH','')


def source_revision():
    paths=[p for p in (SOURCE/'pyteck').rglob('*') if p.suffix in {'.py','.json'}]
    paths += [Path(__file__), ROOT/'start.ps1']
    checksum=hashlib.sha256()
    for path in sorted(paths):
        checksum.update(str(path.relative_to(ROOT)).encode('utf-8'))
        checksum.update(path.read_bytes())
    return checksum.hexdigest()


def service_needs_reload(pid):
    import psutil
    state_path=ROOT/'results/runtime/server.json'
    try:
        state=json.loads(state_path.read_text(encoding='utf-8'))
        if state.get('pid')==pid and state.get('source_revision'):
            return state['source_revision']!=source_revision()
    except (OSError,ValueError): pass
    started=psutil.Process(pid).create_time()
    return any(p.stat().st_mtime>started for p in SOURCE.rglob('*') if p.suffix in {'.py','.json'})


def restart_blockers(pid):
    import psutil
    from pyteck.respecth.cache_maintenance import busy_reasons
    process=psutil.Process(pid)
    reasons=busy_reasons(ROOT)
    workspace=process.environ().get('PYTECK_WORKSPACE')
    if workspace and Path(workspace).resolve()!=ROOT:
        reasons+=busy_reasons(Path(workspace))
    if process.children(recursive=True): reasons.append('服务仍有计算子进程')
    return reasons


def project_service(port, workspace=None):
    import psutil
    for connection in psutil.net_connections(kind='tcp'):
        if connection.status!='LISTEN' or connection.laddr.port!=port or not connection.pid:continue
        try:
            process=psutil.Process(connection.pid)
            arguments=process.cmdline()
            if 'streamlit' not in arguments or 'run' not in arguments:continue
            index=arguments.index('run')
            target=Path(arguments[index+1])
            if not target.is_absolute():target=Path(process.cwd())/target
            if target.resolve() != APP.resolve():
                continue
            if workspace is not None:
                env = process.environ()
                if env.get("PYTECK_L2_UI") != "1" or env.get("PYTECK_WORKSPACE") != str(workspace):
                    continue
            return connection.pid
        except (psutil.Error,IndexError,OSError):continue
    return None


def free_port(port):
    with socket.socket() as stream:
        try:stream.bind(('127.0.0.1',port));return True
        except OSError:return False


def healthy(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/_stcore/health")
        response = connection.getresponse()
        return response.status == 200 and response.read(16).strip() == b"ok"
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def launch(port=8502, no_browser=False, *, workspace=None):
    from pyteck.respecth.workspace_entry import connect
    from pyteck.respecth.workspace_identity import _private_directory

    if not APP.is_file():
        raise RuntimeError(f"找不到界面文件：{APP}")
    selected = workspace or os.environ.get("PYTECK_WORKSPACE")
    if not selected:
        raise ValueError("请通过 --workspace 或 PYTECK_WORKSPACE 选择受控本地工作区。")
    client = connect(selected, start=True)
    root = client.identity.path
    if port < 1024 or port > 65535:
        raise ValueError("Invalid loopback port")
    listener = project_service(port, root)
    url = f"http://127.0.0.1:{port}/"
    if listener and healthy(port):
        if not no_browser:
            webbrowser.open(url)
        return {"pid": listener, "port": port, "url": url, "reused": True}
    if not free_port(port):
        raise RuntimeError("该回环端口正在使用，请指定其他前端端口。")
    runtime = _private_directory(client.identity.runtime / "streamlit")
    log = runtime / (client.identity.key + "-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".log")
    arguments = [sys.executable, "-B", "-m", "streamlit", "run", str(APP), "--server.address", "127.0.0.1",
                 "--server.port", str(port), "--server.headless", "true", "--server.fileWatcherType", "none",
                 "--browser.gatherUsageStats", "false"]
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    environment = {**os.environ, "PYTECK_WORKSPACE": str(root), "PYTECK_L2_UI": "1"}
    with log.open("xb") as stream:
        process = subprocess.Popen(arguments, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL,
                                   stdout=stream, stderr=subprocess.STDOUT, creationflags=flags,
                                   start_new_session=os.name != "nt")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"启动失败，请查看日志：{log}")
        listener = project_service(port, root)
        if listener == process.pid and healthy(port):
            print(f"启动成功：{url}")
            if not no_browser:
                webbrowser.open(url)
            return {"pid": listener, "port": port, "url": url, "log": str(log), "reused": False}
        time.sleep(.25)
    raise RuntimeError(f"前端尚未就绪；日志：{log}")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8502)
    parser.add_argument('--workspace',type=Path)
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    if not 1024<=args.port<=65535:parser.error('port must be between 1024 and 65535')
    try:
        import streamlit,cantera,psutil
        import pyteck.respecth
        if args.check:
            if not APP.is_file():raise RuntimeError('Missing app.py')
            print(f'启动检查通过：Python {sys.version.split()[0]} / Streamlit {streamlit.__version__} / Cantera {cantera.__version__}')
            print(f'实际程序源码：{Path(pyteck.__file__).resolve()}')
            return 0
        launch(args.port,args.no_browser,workspace=args.workspace)
        return 0
    except Exception as error:
        print(str(error),file=sys.stderr)
        return 1


if __name__=='__main__':raise SystemExit(main())
