#!/usr/bin/env python3
"""Owner-local provisioning. Never invoke through a remote worker task."""
import argparse
import grp
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
CONFIG=Path("/etc/personal-ai")
TARGET=Path("/opt/personal-ai")
PRIVATE=CONFIG/"worker-admin-signing.pem"
PUBLIC=CONFIG/"worker-admin-public.pem"
NODE=CONFIG/"worker-admin-node"

def command(argv):
    return subprocess.run(argv,check=True,capture_output=True,timeout=30).stdout

def atomic(path,data,mode,gid=0):
    parent=path.parent
    info=parent.stat()
    if info.st_uid!=0 or stat.S_IMODE(info.st_mode)&0o002:
        raise ValueError("Unsafe installation directory")
    if path.is_symlink():raise ValueError("Refusing symlink destination")
    fd,name=tempfile.mkstemp(dir=parent)
    try:
        os.fchmod(fd,mode);os.fchown(fd,0,gid)
        with os.fdopen(fd,"wb") as out:
            out.write(data);out.flush();os.fsync(out.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def controller():
    gid=grp.getgrnam("pai-api").gr_gid
    if not PRIVATE.exists():
        with tempfile.TemporaryDirectory(prefix="coneale-admin-key-") as d:
            p=Path(d)/"key"
            command(["/usr/bin/openssl","genpkey","-algorithm","ED25519","-out",str(p)])
            atomic(PRIVATE,p.read_bytes(),0o640,gid)
    st=PRIVATE.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid!=0 or st.st_gid!=gid or stat.S_IMODE(st.st_mode)!=0o640:
        raise ValueError("Unexpected signing key ownership or permissions")
    public=command(["/usr/bin/openssl","pkey","-in",str(PRIVATE),"-pubout"])
    atomic(PUBLIC,public,0o644)
    print("Controller signing key ready; copy only the public PEM to each approved worker.")
    print(PUBLIC)

def worker(node,public_key):
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}",node) or node=="oracle":
        raise ValueError("Use an enrolled worker ID, never the control plane")
    raw=Path(public_key).read_bytes()
    if len(raw)>8192:raise ValueError("Invalid public key")
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"public.pem";p.write_bytes(raw)
        info=command(["/usr/bin/openssl","pkey","-pubin","-in",str(p),"-text","-noout"])
        if b"ED25519 Public-Key" not in info:raise ValueError("Ed25519 public key required")
    sources={TARGET/"control-plane"/f: (ROOT/"control-plane"/f,0o644) for f in ("worker_admin.py","package_management.py","remote_ssh.py","authorization/scopes.py")}
    sources.update({TARGET/"node-agent"/f:(ROOT/"node-agent"/f,0o644) for f in ("core/agent.py","execution/runner.py")})
    sources.update({Path("/usr/local/libexec")/f:(ROOT/"deployment/privileged"/f,0o755) for f in ("pai-privileged","pai-worker-admin")})
    files={dest:(src.read_bytes(),mode) for dest,(src,mode) in sources.items()}
    files[PUBLIC]=(raw,0o644);files[NODE]=(node.encode()+b"\n",0o644)
    units=[u for u in ("personal-ai-node-oracle-staging.service","personal-ai-node.service") if subprocess.run(["systemctl","is-active","--quiet",u]).returncode==0]
    if not units:raise ValueError("No active supported worker unit")
    backup=Path(tempfile.mkdtemp(prefix="coneale-worker-admin-",dir="/var/backups"))
    old={}
    try:
        for dest in files:
            if dest.exists() or dest.is_symlink():
                st=dest.lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_uid!=0:raise ValueError("Unsafe existing target")
                copy=backup/str(len(old));shutil.copyfile(dest,copy);copy.chmod(0o600)
                old[dest]=(copy,stat.S_IMODE(st.st_mode),st.st_gid)
            else:old[dest]=None
        for dest,(data,mode) in files.items():atomic(dest,data,mode)
        for unit in units:command(["systemctl","restart",unit]);command(["systemctl","is-active","--quiet",unit])
    except Exception:
        for dest,prior in old.items():
            if prior:atomic(dest,prior[0].read_bytes(),prior[1],prior[2])
            elif dest.exists():dest.unlink()
        for unit in units:subprocess.run(["systemctl","restart",unit],check=False)
        raise
    print("Worker helper installed; verify heartbeat and independently approved root probe.")
    print("Protected backup:",backup)

def main():
    if os.geteuid()!=0 or not os.isatty(0):
        raise SystemExit("Run in an interactive owner administrator session")
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=["controller","worker"])
    parser.add_argument("--node-id")
    parser.add_argument("--public-key")
    args=parser.parse_args()
    revision=command(["git","-C",str(ROOT),"rev-parse","HEAD"]).decode().strip()
    if command(["git","-C",str(ROOT),"diff","HEAD","--name-only"]).strip():
        raise SystemExit("Use a clean reviewed release checkout")
    if input("Type the reviewed commit SHA to authorize local installation: ").strip()!=revision:
        raise SystemExit("Not authorized")
    if args.mode=="controller":controller()
    else:
        if not args.node_id or not args.public_key:raise SystemExit("Specify --node-id and --public-key")
        worker(args.node_id,args.public_key)

if __name__=="__main__":
    main()
