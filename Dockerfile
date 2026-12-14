# The official NeoDB image with the patches applied (see README).
# Upgrading NeoDB: change FROM and rebuild; the build fails if a patch no longer applies.
FROM neodb/neodb:0.22.0
USER root
COPY neodb-site-config.patch neodb-douban-date.patch neodb-book-credits.patch takahe-site-config.patch /tmp/patches/
RUN cd /neodb \
 && patch -p1 < /tmp/patches/neodb-site-config.patch \
 && patch -p1 < /tmp/patches/neodb-douban-date.patch \
 && patch -p1 < /tmp/patches/neodb-book-credits.patch \
 && /neodb-venv/bin/django-admin compilemessages -l zh_Hans -l zh_Hant \
 && cd /takahe \
 && patch -p1 < /tmp/patches/takahe-site-config.patch \
 && rm -rf /tmp/patches
USER app:app
