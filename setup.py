#!/usr/bin/env python3
"""
WSL Serial Debug Tool - Simple Setup
"""

from setuptools import setup
import os

# Read README
def read_readme():
    with open('README.md', 'r', encoding='utf-8') as f:
        return f.read()

setup(
    name='wsl-serial-tool',
    version='2.1.0',
    description='A simple and fast serial communication tool for WSL',
    long_description=read_readme(),
    long_description_content_type='text/markdown',
    author='WSL Serial Tool Developer',
    author_email='your.email@example.com',
    url='https://github.com/YOUR_USERNAME/wsl-serial-tool',
    py_modules=['wsl_serial'],
    entry_points={
        'console_scripts': [
            'wsl-serial=wsl_serial:main',
        ],
    },
    classifiers=[
        'Development Status :: 4 - Beta',
        'License :: OSI Approved :: MIT License',
        'Programming Language :: Python :: 3',
        'Programming Language :: Python :: 3.6',
        'Operating System :: Microsoft :: Windows',
    ],
    python_requires='>=3.6',
    keywords='serial debugging wsl android',
)
