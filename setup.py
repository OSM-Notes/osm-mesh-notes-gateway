"""Setup script for gateway package."""

from setuptools import setup, find_packages

setup(
    name="lora-osm-notes-gateway",
    version="1.0.0",
    description="Gateway Meshtastic USB → OSM Notes for Raspberry Pi",
    packages=find_packages(where="src"),
    package_dir={"": "src"},
    package_data={"gateway": ["dashboard_static/*"]},
    python_requires=">=3.8",
    install_requires=[
        "pyserial>=3.5",
        "protobuf>=4.25.0",
        "requests>=2.31.0",
        "python-dotenv>=1.0.0",
        "meshtastic>=2.0.0",
        "pytz>=2023.3",
    ],
    entry_points={
        "console_scripts": [
            "lora-osmnotes=gateway.main:main",
        ],
    },
)
