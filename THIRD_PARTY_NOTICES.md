# Third-party notices

Atlas's own code is MIT licensed (see [LICENSE](LICENSE)). The components below keep their own licences. Tailwind CSS is distributed as a generated stylesheet.
The remaining components are downloaded at run or build time.

| Component | Use | Licence |
| --- | --- | --- |
| [FastAPI](https://github.com/fastapi/fastapi), [Starlette](https://github.com/encode/starlette), [Pydantic](https://github.com/pydantic/pydantic) | Web framework | MIT |
| [Uvicorn](https://github.com/encode/uvicorn) | Local development server | BSD 3-Clause |
| [Hypercorn](https://github.com/pgjones/hypercorn) | Production server (HTTP/2) | MIT |
| [HTTPX](https://github.com/encode/httpx) | Meta and Google API calls | BSD 3-Clause |
| [python-multipart](https://github.com/Kludex/python-multipart) | File uploads | Apache License 2.0 |
| [python-dotenv](https://github.com/theskumar/python-dotenv) | Local `.env` files | BSD 3-Clause |
| [itsdangerous](https://github.com/pallets/itsdangerous) | Signed session cookies | BSD 3-Clause |
| [cryptography](https://github.com/pyca/cryptography) | Session and token encryption | Apache License 2.0 or BSD 3-Clause |
| [Firebase Admin SDK for Python](https://github.com/firebase/firebase-admin-python), [Google Cloud Firestore client](https://github.com/googleapis/python-firestore) | Sessions, workspaces and launch history | Apache License 2.0 |
| [Tailwind CSS](https://github.com/tailwindlabs/tailwindcss) (v3.4.17, precompiled locally) | Page styling | MIT |
| [ImageMagick](https://imagemagick.org/) (Debian package installed in the container image) | Image processing | ImageMagick License |
| [FFmpeg](https://ffmpeg.org/) (Debian package installed in the container image) | Video processing | LGPL 2.1 or later / GPL 2 or later, depending on the build |
| [pytest](https://github.com/pytest-dev/pytest) | Tests | MIT |

Python versions are pinned in `requirements.txt`. A container image built from `Dockerfile` contains
ImageMagick, FFmpeg and the other Debian packages from `python:3.11-slim`, under their own licences. If you
redistribute that image, include their notices.

Meta, Facebook, Instagram and Google Drive are trademarks of their owners. They are used only to describe
compatibility. Atlas is not affiliated with or endorsed by Meta or Google.

## Tailwind CSS licence

MIT License

Copyright (c) Tailwind Labs, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
