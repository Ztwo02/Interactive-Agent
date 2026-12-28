"""Offline exercise only. It has no cluster or database permissions and binds to loopback."""
import argparse
from datetime import datetime, timezone
import json
import secrets

from aiohttp import web

from backend.window_tool import NAME, SERVER, SPEC, VERSION


def service(target, state, *, token=None, stream=False, spec=None, calls=None, alter=None):
    async def rpc(request):
        if request.headers.get("Origin") or request.host.partition(":")[0] not in ("127.0.0.1","localhost"):
            raise web.HTTPForbidden()
        if token and not secrets.compare_digest(request.headers.get("Authorization",""), "Bearer "+token):
            raise web.HTTPUnauthorized()
        data = await request.json()
        method = data.get("method")
        if calls is not None:
            calls.append(data)
        if method != "initialize" and request.headers.get("MCP-Protocol-Version") != VERSION:
            raise web.HTTPBadRequest()
        if method == "initialize":
            result = {"protocolVersion": VERSION, "serverInfo":SERVER,
                      "capabilities":{"tools":{"listChanged":False}}}
        elif method == "notifications/initialized":
            return web.Response(status=202)
        elif method == "tools/list":
            result = {"tools":[spec or SPEC]}
        elif method == "tools/call" and data.get("params") == {"name":NAME,"arguments":{"target":target}}:
            values = {"target":target,"sampled_at":datetime.now(timezone.utc).isoformat(),"state":state}
            result = {"content":[{"type":"text","text":json.dumps(values)}],"structuredContent":values}
            if alter:
                alter(result)
        else:
            raise web.HTTPBadRequest()
        reply = {"jsonrpc":"2.0","id":data["id"],"result":result}
        if stream:
            body = ": heartbeat\n\nevent: message\ndata: "+json.dumps(reply)+"\n\n"
            return web.Response(body=body.encode(),content_type="text/event-stream")
        return web.json_response(reply)

    async def no_stream(request):
        raise web.HTTPMethodNotAllowed(request.method, ["POST"])

    app=web.Application(client_max_size=8192)
    app.router.add_post("/mcp",rpc)
    app.router.add_get("/mcp",no_stream)
    return app


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18761)
    parser.add_argument("--target", default="order-test")
    parser.add_argument("--state", choices=["open","closed","unknown"],default="unknown")
    opts=parser.parse_args()
    web.run_app(service(opts.target,opts.state),host="127.0.0.1",port=opts.port,access_log=None)
