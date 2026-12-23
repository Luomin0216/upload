"""Run an HTTPS-only frontend for the existing loopback worker. No app.py import."""
import argparse
import ipaddress
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

BACKEND = "http://127.0.0.1:8005"
DATA = Path(__file__).resolve().parents[1] / "data" / "forge-https"
CERT = DATA / "forge.crt"
KEY = DATA / "forge.key"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)


@app.api_route("/workbench", methods=["GET", "HEAD"])
@app.api_route("/workbench/{part:path}", methods=["GET", "HEAD", "POST"])
async def relay(request: Request, part: str = ""):
    path = request.scope["path"]
    if request.method == "POST":
        if path != "/workbench/api/actions":
            return Response(status_code=404)
    elif not re.fullmatch(r"/workbench(?:/?|/ui/(?:style\.css|work\.js)|/api/state|/api/tasks/(?:[0-9]{1,16}|w-[0-9a-f]{24}))", path):
        return Response(status_code=404)
    if path.startswith("/workbench/api/") and not request.headers.get("authorization","").startswith("Bearer "):
        return Response(status_code=401)
    body = bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>65536:
            return Response(status_code=413)
        body.extend(chunk)
    headers = {k:request.headers[k] for k in ("authorization","content-type") if k in request.headers}
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=135) as client:
            r=await client.request(request.method, BACKEND+path, headers=headers, content=bytes(body))
    except httpx.HTTPError:
        return Response("Local workbench unavailable",status_code=502)
    keep = ("content-type","cache-control","content-security-policy","x-content-type-options","referrer-policy")
    return Response(r.content,status_code=r.status_code,headers={k:r.headers[k] for k in keep if k in r.headers})


def prepare(ip):
    with httpx.Client(trust_env=False, timeout=6) as client:
        if (client.get(BACKEND+"/workbench").status_code!=200 or
                client.get(BACKEND+"/workbench/api/state").status_code!=401):
            raise SystemExit("Enable the workbench on 127.0.0.1:8005 first (expected 200 and 401).")
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not CERT.exists() and not KEY.exists():
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
            "-days","365","-subj","/CN="+ip,"-addext","subjectAltName=IP:"+ip,
            "-addext","basicConstraints=critical,CA:FALSE","-addext","extendedKeyUsage=serverAuth",
            "-keyout",str(KEY),"-out",str(CERT)],check=True,stderr=subprocess.PIPE)
    KEY.chmod(0o600)
    check=subprocess.check_output(["openssl","x509","-in",str(CERT),"-noout","-checkip",ip],text=True)
    if "does match" not in check:
        raise SystemExit("Certificate IP mismatch. Back up data/forge-https and move it aside before regenerating.")
    subprocess.run(["openssl","x509","-in",str(CERT),"-noout","-checkend","60",
                    "-sha256","-fingerprint","-enddate"],check=True)
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(CERT,KEY)


def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ip",type=ipaddress.IPv4Address)
    parser.add_argument("--port",type=int,default=18005)
    parser.add_argument("--serve",action="store_true",help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.serve:
        uvicorn.run(app,host="0.0.0.0",port=args.port,proxy_headers=False,access_log=False,
                    ssl_keyfile=str(KEY),ssl_certfile=str(CERT),limit_concurrency=40)
        return
    ip=str(args.ip)
    prepare(ip)
    # Probe on loopback with the actual certificate IP as the TLS identity.
    import socket
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        probe.bind(("0.0.0.0",args.port))
    log=DATA/"server.log"
    with log.open("ab") as stream:
        child=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),ip,"--port",str(args.port),"--serve"],
            stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
    context=ssl.create_default_context(cafile=str(CERT))
    try:
        for _ in range(60):
            if child.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1",args.port),timeout=5) as raw:
                    with context.wrap_socket(raw,server_hostname=ip) as conn:
                        conn.sendall(f"GET /workbench HTTP/1.1\r\nHost: {ip}:{args.port}\r\nConnection: close\r\n\r\n".encode())
                        if conn.makefile("rb").readline().startswith(b"HTTP/1.1 200 "):
                            (DATA/"server.pid").write_text(str(child.pid)+"\n")
                            print(f"Ready: https://{ip}:{args.port}/workbench  PID={child.pid}")
                            return
            except ConnectionRefusedError:
                time.sleep(.2)
                continue
            break
        raise SystemExit("Startup failed. Check "+str(log))
    except BaseException:
        if child.poll() is None:
            child.terminate()
        raise


if __name__=="__main__":
    main()
