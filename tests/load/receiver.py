"""The customers' servers in the load test: answers every request with 200 after a short delay."""

import asyncio
import os
import re
import ssl

DELAY = float(os.environ["RECEIVER_DELAY_SECONDS"])
ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
        length = re.search(rb"(?i)\r\ncontent-length: (\d+)", head)
        await reader.readexactly(int(length[1]) if length else 0)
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
