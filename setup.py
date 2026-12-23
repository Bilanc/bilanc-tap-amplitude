#!/usr/bin/env python

from setuptools import setup

setup(
    name="tap-amplitude",
    version="0.1.0",
    description="Singer.io tap for extracting experiments and flags from the Amplitude Experiment Management API",
    author="bilanc",
    url="http://singer.io",
    classifiers=["Programming Language :: Python :: 3 :: Only"],
    install_requires=[
        "singer-python==5.12.1",
        "requests==2.33.0",
        "urllib3==1.26.20",
        "backoff==1.8.0",
    ],
    extras_require={"dev": ["pytest"]},
    entry_points="""
          [console_scripts]
          tap-amplitude=tap_amplitude:main
      """,
    packages=["tap_amplitude"],
    package_data={"tap_amplitude": ["schemas/*.json"]},
    include_package_data=True,
)
