"""Forward the loopback preview to one web service on an isolated Docker network."""

import asyncio
import socket
import sys


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.write_eof()


async def relay(client_reader, client_writer):
    upstream = None
    try:
        loop = asyncio.get_running_loop()
        address = await loop.getaddrinfo("brain-preview-target", int(sys.argv[1]), family=socket.AF_INET,
                                         type=socket.SOCK_STREAM)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setblocking(False)
            # Limit upstream connections to the isolated interface even if DNS returns a wrong address.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"project0\0")
            await asyncio.wait_for(loop.sock_connect(sock, address[0][4]), timeout=5)
            upstream_reader, upstream = await asyncio.open_connection(sock=sock)
            async with asyncio.TaskGroup() as group:
                group.create_task(copy(client_reader, upstream))
                group.create_task(copy(upstream_reader, client_writer))
    except* (OSError, TimeoutError):
        pass
    finally:
        if upstream is not None:
            upstream.close()
        client_writer.close()


async def main():
    async with await asyncio.start_server(relay, "0.0.0.0", 8080) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
