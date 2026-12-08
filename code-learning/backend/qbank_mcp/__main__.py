"""stdio 入口：python -m qbank_mcp。"""

from qbank_mcp.server import server


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
