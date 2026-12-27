"""The customers' servers in the load test and in scripts/journey.sh: answers every request with
200 after a short delay. With RECEIVER_LOG it prints the SHA-256 of each body."""

import asyncio
import hashlib
import os
import re
import ssl

DELAY = float(os.environ["RECEIVER_DELAY_SECONDS"])
LOG = bool(os.environ.get("RECEIVER_LOG"))
ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        length = re.search(rb"(?i)\r\ncontent-length: (\d+)", head)
        body = await reader.readexactly(int(length[1]) if length else 0)
        if LOG:
            print(hashlib.sha256(body).hexdigest(), flush=True)
        await asyncio.sleep(DELAY)
        writer.write(ANSWER)
        await writer.drain()
    except (OSError, asyncio.IncompleteReadError):
        pass  # the health check only opens a connection
    finally:
        writer.close()


async def main() -> None:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/tls/cert.pem", "/tls/key.pem")
    server = await asyncio.start_server(answer, "0.0.0.0", 443, ssl=context, backlog=512)  # noqa: S104
    async with server:
        await server.serve_forever()


asyncio.run(main())
