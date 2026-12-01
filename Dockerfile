# Minimal image for turing-screen.
# - Pillow is built from source with only PNG (zlib) and FreeType support.
# - Python is copied from the official image without pip, tests, curses, sqlite, tkinter ...,
#   with precompiled bytecode (.pyc) for a fast start. ssl, urllib, http, json and email stay: the
#   weather, Pi-hole/AdGuard and public IP widgets call web APIs (weather over HTTPS).
# - The final image is built FROM scratch: musl, busybox, the shared libraries the copied binaries
#   need (OpenSSL for HTTPS) and CA certificates, nothing else (no apk). Unused stdlib modules were checked by running the
#   program and listing sys.modules (see Dockerfile history in git).

ARG PYTHON=3.13
ARG ALPINE=3.24

FROM python:${PYTHON}-alpine${ALPINE} AS build
RUN apk add --no-cache build-base linux-headers zlib-dev freetype-dev
COPY requirements.txt /tmp/
# Config settings only reach Pillow when it is named on the command line, so it is installed first
RUN PILLOW=$(grep -i '^pillow' /tmp/requirements.txt) \
 && pip install --no-cache-dir --prefix=/install --no-binary=pillow "$PILLOW" \
      -C jpeg=disable -C tiff=disable -C webp=disable -C lcms=disable -C avif=disable \
      -C imagequant=disable -C xcb=disable -C raqm=disable -C jpeg2000=disable \
 && PYTHONPATH=$(echo /install/lib/python*/site-packages) \
    pip install --no-cache-dir --prefix=/install -r /tmp/requirements.txt \
 && find /install -depth \( -name '__pycache__' -o -name 'tests' -o -name '*.pyi' \) -exec rm -rf {} + \
 && find /install -name '*.so' -exec strip --strip-unneeded {} +

# Trim the interpreter and list the shared libraries it still needs
FROM python:${PYTHON}-alpine${ALPINE} AS python
ARG PYTHON
COPY --from=build /install /usr/local
RUN apk add --no-cache scanelf \
 && L=/usr/local/lib/python${PYTHON} \
 && rm -rf $L/ensurepip $L/idlelib $L/tkinter $L/turtledemo $L/test $L/lib2to3 $L/pydoc_data \
           $L/sqlite3 $L/curses $L/dbm $L/venv $L/site-packages/pip* $L/config-* \
           $L/lib-dynload/_tkinter* $L/lib-dynload/_sqlite3* \
           $L/lib-dynload/_curses* $L/lib-dynload/readline* $L/lib-dynload/_dbm* $L/lib-dynload/_gdbm* \
           $L/lib-dynload/_test* $L/lib-dynload/xx* \
           $L/asyncio $L/xml $L/multiprocessing $L/unittest $L/_pyrepl \
           $L/html $L/ctypes $L/concurrent $L/xmlrpc $L/wsgiref $L/zoneinfo $L/tomllib \
           $L/turtle.py $L/pydoc.py $L/doctest.py $L/tarfile.py $L/_pydecimal.py $L/mailbox.py \
           $L/smtplib.py $L/imaplib.py $L/ftplib.py $L/poplib.py $L/nntplib.py $L/pdb.py \
           $L/lib-dynload/_asyncio* $L/lib-dynload/_ctypes* $L/lib-dynload/_multiprocessing* \
           $L/lib-dynload/_posixshmem* $L/lib-dynload/_elementtree* $L/lib-dynload/pyexpat* \
           $L/lib-dynload/_codecs_* $L/lib-dynload/_multibytecodec* $L/lib-dynload/_uuid* \
           $L/lib-dynload/_zoneinfo* $L/lib-dynload/mmap* $L/lib-dynload/_xx* \
           /usr/local/bin/pip* /usr/local/bin/idle* /usr/local/bin/pydoc* /usr/local/bin/*-config \
           /usr/local/include /usr/local/share /usr/local/lib/pkgconfig /usr/local/lib/*.a \
 && find $L/encodings -name '*.py' ! -name '__init__.py' ! -name 'aliases.py' ! -name 'utf_8*.py' \
      ! -name 'ascii.py' ! -name 'latin_1.py' ! -name 'idna.py' ! -name 'punycode.py' \
      ! -name 'raw_unicode_escape.py' ! -name 'unicode_escape.py' -delete \
 && find /usr/local -depth -name '__pycache__' -exec rm -rf {} + \
 && python3 -m compileall -q -j 0 $L >/dev/null \
 && find /usr/local -name '*.so*' -exec strip --strip-unneeded {} + 2>/dev/null; \
    scanelf --needed --nobanner --format '%n#p' --recursive /usr/local \
      | tr ',' '\n' | sort -u \
      | awk 'system("[ -e /usr/local/lib/" $1 " ]") == 0 { next } { print "so:" $1 }' > /usr/local/.runtime-deps

FROM alpine:${ALPINE} AS rootfs
COPY --from=python /usr/local /usr/local
RUN apk add --no-cache $(cat /usr/local/.runtime-deps) ca-certificates-bundle && rm /usr/local/.runtime-deps \
 && apk add --no-cache scanelf \
 && rm -rf /sbin/apk /lib/apk /etc/apk /usr/share/apk /var/cache/apk /usr/bin/ssl_client \
           /usr/lib/libapk* /usr/lib/engines-* /usr/lib/ossl-modules /etc/ssl/misc /etc/ssl/private \
           /usr/share/man /usr/share/doc \
 && missing=$(scanelf --needed --nobanner --format '%n#p' --recursive /usr /lib /bin /sbin \
      | tr ',' '\n' | sort -u | while read so; do \
          [ -e /lib/$so ] || [ -e /usr/lib/$so ] || [ -e /usr/local/lib/$so ] || echo $so; done) \
 && [ -z "$missing" ] || { echo "missing shared libraries: $missing"; exit 1; } \
 && rm -f /usr/bin/scanelf

FROM scratch
COPY --from=rootfs / /
WORKDIR /app
COPY tss/ tss/
COPY fonts/ fonts/
COPY themes/ themes/
COPY config.yaml .
# Precompiled bytecode: the file system is read-only at run time, so without it every start
# compiles all imported modules again (over a minute on a busy Orange Pi Zero3)
RUN python3 -m compileall -q /app/tss
ENV PATH=/usr/local/bin:/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 LANG=C.UTF-8
USER 65534:65534
ENTRYPOINT ["python3", "-m", "tss"]
