"""Internal sync job runner. No direct Internet access or fallback."""
import os

import aiohttp

from .private_net import internal_client, private_url
from .public_git import Denied, Unavailable, Refused, MAX_BYTES, unbundle
from .sync_protocol import authorization, Ref


def settings():
    auth = authorization()
    url = private_url(os.getenv("IA_SYNC_URL", ""))
    return url, auth


async def fetch_snapshot(source):
    fields = Ref.fields(source)
    try:
        base, token = settings()
        async with internal_client(base, ca=os.getenv("IA_SYNC_CA"), timeout=135) as client:
            async with client.post(base+"/v1/snapshot", json=fields, allow_redirects=False,
                                   auto_decompress=False, headers={"Authorization":token}) as response:
                if response.status == 410:
                    raise Denied("公开仓库或分支已删除、迁移或不再公开。")
                if response.status == 204 and source.revision:
                    return source.revision, None
                if response.status in (400, 413, 422):
                    raise Refused("公开目录未通过检查，请核对来源清单、文档大小与历史版本。")
                if response.status != 200 or response.content_type != "application/zip":
                    raise Unavailable("下载端未返回有效快照，请核对网络与同步配置。")
                data = bytearray()
                async for piece in response.content.iter_chunked(65536):
                    data.extend(piece)
                    if len(data) > MAX_BYTES:
                        raise Refused("公开目录同步包超过大小限制。")
                return unbundle(source, data)
    except Refused:
        raise
    except (ValueError, OSError, aiohttp.ClientError):
        raise Unavailable("无法访问内网下载服务，未切换到公网。") from None
