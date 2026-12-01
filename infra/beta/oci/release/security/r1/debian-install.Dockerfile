RUN --network=none --mount=type=bind,from=debs,source=.,target=/debs,ro \
    dpkg --install /debs/*.deb \
    && test -z "$(dpkg --audit)"
