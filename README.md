# [CLU](https://tron.fandom.com/wiki/Clu)

[![Python Versions](https://img.shields.io/badge/python-%3E=3.10-blue)](https://docs.python.org/3/)
[![PyPI version](https://badge.fury.io/py/sdss-clu.svg)](https://badge.fury.io/py/sdss-clu)
[![Build Status](https://github.com/sdss/clu/actions/workflows/test.yml/badge.svg)](https://github.com/sdss/clu/actions)
[![Documentation Status](https://img.shields.io/readthedocs/clu/latest?label=docs)](https://clu.readthedocs.io/en/latest/?badge=latest)
[![Coverage Status](https://codecov.io/gh/sdss/clu/graph/badge.svg?token=HMjFocCIql)](https://codecov.io/gh/sdss/clu)
[![DOI](https://zenodo.org/badge/183817446.svg)](https://zenodo.org/badge/latestdoi/183817446)

[CLU](https://tron.fandom.com/wiki/Clu) implements a new protocol for SDSS actor while providing support for legacy-style actor.

## Features

- Asynchronous API based on [asyncio](https://docs.python.org/3/library/asyncio.html).
- New-style actor with message passing based on [AMQP](https://www.amqp.org/) and [RabbitMQ](https://rabbitmq.com).
- Legacy-style actor for TCP socket communication via [tron](https://github.com/sdss/tron).
- Tools for device handling.
- Messages are validated JSON strings.
- [click](https://click.palletsprojects.com/en/stable/)-enabled command parser.

## Installation

`CLU` can be installed using `pip` as

```console
pip install sdss-clu
```

or from source

```console
git clone https://github.com/sdss/clu
cd clu
pip install .
```

### Development

`clu` uses [uv](https://docs.astral.sh/uv/) for dependency management and packaging. To work with an editable install it's recommended that you setup `uv` and install `clu` in a virtual environment by doing

```console
uv sync --all-groups --all-extras
```

although it is also possible to install it using `pip` in editable mode

```console
pip install -e .
```

We use [ruff](https://ruff.rs) for linting and formatting. To check that your code conforms to the style guide run

```console
ruff check python tests
ruff format --check python tests
```

## Quick start

Creating a new actor with `CLU` is easy. To instantiate and run an actor you can simply do

```python
import asyncio
from clu import AMQPActor

async def main():
    actor = await AMQPActor('my_actor').start()
    await actor.run_forever()

asyncio.run(main())
```

Next, head to the [Getting started](https://clu.readthedocs.io/en/latest/getting-started.html) section for more information about using actors. More examples are available in the [examples](https://clu.readthedocs.io/en/latest/examples.html) section.

## Why a new messaging protocol for SDSS?

Say whatever you want about it, the [current SDSS message passing protocol](https://clu.readthedocs.io/en/latest/legacy.html) based on `Tron`, `opscore`, and `actorcore` is stable and robust. So, why should we replace it? Here is a list of reasons:

- It reinvents the wheel. Ok, in all honesty `Tron` and `opscore` were written when wheel were still not completely circular, but the truth is that nowadays there are more robust, standard, and better documented technologies out there for message passing.
- We can remove the need for a central hub product by relying in open-source message brokers such as [RabbitMQ](https://rabbitmq.com).
- `Tron` and `opscore` are Python 2 and it's unclear the amount of effort that would be needed to convert them to Python 3.
- While there is some documentation for `Tron` and `opscore`, and the code is well written, it's also cumbersome and difficult to modify by people that didn't write it. It's ultimately non-maintainable.
- The `opsctore`/`actorkeys` datamodel is custom-built and extremely difficult to maintain. Standard solutions such as JSON with a [JSON schema](https://json-schema.org/) validator should be preferred.
- [asyncio](https://docs.python.org/3/library/asyncio.html) provides an asynchronous API that is cleaner and easier to code than using threads. It is also more readable and less convoluted than [twisted](https://twistedmatrix.com/trac/) and it's a Python core library with very active development.
- CLU uses [click](https://click.palletsprojects.com/en/stable/) for parsing commands, providing a well-defined, easy to use parser.
