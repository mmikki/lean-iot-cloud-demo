# Components and licences

This repository's own code is under Apache 2.0. What it runs has its own
licences. This is a list, not legal advice: [production.md](production.md),
section 2, says what to watch for.

## Programs and container images

| Component | Version | Licence |
|---|---|---|
| **EMQX** | 6.3.3 | **Business Source License 1.1: not open source** |
| PostgreSQL | 18 | PostgreSQL License |
| Python | 3.13 | PSF License 2.0 |
| lean-c-iot-client, and the parts it links | 0.12.0 | Apache 2.0. Its own repository lists the parts |
| SoftHSM2 | Debian's | BSD-2-Clause |
| OpenSC | Debian's | LGPL 2.1 or later |
| QEMU, which runs the emulated boards | Debian's | GPL 2.0 |
| GCC for Arm and newlib, which build the firmware | Debian's | GPL 3.0 with the runtime exception; newlib's own, permissive |
| Mosquitto, the broker of the site | Debian's, 2.0 | EPL 2.0 or EDL 1.0 (BSD-3-Clause) |
| Debian, the base of the images | | Many; in each image under `/usr/share/doc` |
| Playwright, for a test only | 1.49.0 | Apache 2.0 |

## Python packages

As each package states it, from the image built with `requirements.lock`.
Two are worth a look if you distribute a product with them: **psycopg** is
under LGPL 3.0, and certifi under MPL 2.0.

| Package | Version | Licence |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | Mozilla Public License 2.0 (MPL 2.0) |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| fastapi | 0.168.4 | MIT |
| h11 | 0.16.0 | MIT License |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| Jinja2 | 3.1.6 | BSD License |
| jsonschema | 4.26.0 | MIT |
| jsonschema-path | 0.5.0 | Apache Software License |
| jsonschema-specifications | 2025.9.1 | MIT |
| lazy-object-proxy | 1.13.1 | BSD-2-Clause |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| openapi-schema-validator | 0.9.0 | BSD License |
| openapi-spec-validator | 0.9.0 | Apache-2.0 |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| paho-mqtt | 2.2.0 | EPL-2.0 OR BSD-3-Clause |
| pathable | 0.6.0 | Apache Software License |
| pluggy | 1.7.0 | MIT License |
| psycopg | 3.3.11 | LGPL-3.0-only |
| psycopg-binary | 3.3.11 | LGPL-3.0-only |
| pycparser | 3.12 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| Pygments | 2.21.1 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| python-dotenv | 1.2.4 | ? |
| PyYAML | 6.0.5 | MIT License |
| referencing | 0.37.0 | MIT |
| rfc3339-validator | 0.1.4 | MIT License |
| rpds-py | 2026.9.1 | MIT |
| six | 1.17.0 | MIT License |
| starlette | 1.11.2 | BSD-3-Clause |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.58.0 | BSD-3-Clause |
