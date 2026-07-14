"""Test shared configuration and fixtures."""
import os
import struct
import tempfile
import zlib

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base


@pytest_asyncio.fixture
async def db_session():
    """Temporary in-memory DB session for testing."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        yield session

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.fixture
def tmp_output_dir():
    """Temporary output directory for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


def _create_minimal_png(path: str) -> None:
    """Create a minimal valid 1x1 white pixel PNG file."""
    signature = b"\x89PNG\r\n\x1a\n"
    # IHDR chunk
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    ihdr_crc = zlib.crc32(b"IHDR" + ihdr_data)
    ihdr = struct.pack(">I", 13) + b"IHDR" + ihdr_data + struct.pack(">I", ihdr_crc & 0xFFFFFFFF)
    # IDAT chunk
    raw_data = zlib.compress(b"\x00\xFF\xFF\xFF")
    idat_crc = zlib.crc32(b"IDAT" + raw_data)
    idat = struct.pack(">I", len(raw_data)) + b"IDAT" + raw_data + struct.pack(">I", idat_crc & 0xFFFFFFFF)
    # IEND chunk
    iend_crc = zlib.crc32(b"IEND")
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", iend_crc & 0xFFFFFFFF)

    with open(path, "wb") as f:
        f.write(signature + ihdr + idat + iend)


@pytest.fixture
def sample_png_dir(tmp_output_dir):
    """Directory containing sample PNG files for testing."""
    screenshots_dir = os.path.join(tmp_output_dir, "screenshots")
    os.makedirs(screenshots_dir)
    _create_minimal_png(os.path.join(screenshots_dir, "test_001.png"))
    _create_minimal_png(os.path.join(screenshots_dir, "test_002.png"))
    yield tmp_output_dir


@pytest.fixture
def mock_ai_response():
    """Mock AI API response for testing."""
    return {
        "content": [
            {
                "type": "text",
                "text": '{"html": "<html><body>Test</body></html>", "css": "body { margin: 0; }", "js": ""}',
            }
        ]
    }
