# Build the checkout's packages, then bake them into a pinned RHDH host.
# No APME release or host Node installation is needed by tox -e build.
ARG NODE_IMAGE=registry.access.redhat.com/ubi10/nodejs-24-minimal:10.2
ARG RHDH_IMAGE=quay.io/rhdh-community/rhdh@sha256:f11bc482c4d9271fc076c57c97ee224b1082e25df9fbb02e2a862da0cdf1b7a7

FROM ${NODE_IMAGE} AS plugins
USER root
WORKDIR /app
COPY package.json package-lock.json tsconfig.json ./
COPY frontend/packages/apme-client/package.json frontend/packages/apme-client/
COPY frontend/packages/ui-workflow/package.json frontend/packages/ui-workflow/
COPY frontend/backstage/plugins/backstage-apme/package.json frontend/backstage/plugins/backstage-apme/
COPY frontend/backstage/plugins/backstage-apme-backend/package.json frontend/backstage/plugins/backstage-apme-backend/
COPY containers/rhdh/plugin/package.json containers/rhdh/plugin/
RUN npm ci
COPY frontend/packages frontend/packages
COPY frontend/backstage frontend/backstage
COPY frontend/public/apme.svg frontend/public/apme.svg
COPY containers/rhdh/plugin containers/rhdh/plugin
RUN npm run build && node frontend/backstage/scripts/build-rhdh.mjs

FROM ${RHDH_IMAGE}
USER root
WORKDIR /opt/app-root/src
COPY --from=plugins /app/containers/rhdh/plugin/dist-dynamic local-plugins/apme-frontend
COPY --from=plugins /app/frontend/backstage/plugins/backstage-apme-backend/dist-dynamic local-plugins/apme-backend
COPY containers/rhdh/guest-provider local-plugins/guest-provider
COPY containers/rhdh/app-config.yaml containers/rhdh/app-config.yaml
COPY containers/rhdh/dynamic-plugins.yaml dynamic-plugins.yaml
COPY containers/rhdh/entrypoint.sh /entrypoint.sh
# Install at image-build time. Startup needs no registry or package downloads.
# Refresh the timestamps on unversioned federation files after installation.
RUN ./install-dynamic-plugins.sh dynamic-plugins-root \
    && find dynamic-plugins-root -type f \( -name mf-manifest.json -o -name mf-stats.json -o -name remoteEntry.js \) -exec touch {} + \
    && mkdir -p /etc/nginx/conf.d \
    && chmod -R a+rX local-plugins dynamic-plugins-root containers/rhdh \
    && chmod a+rx /entrypoint.sh \
    && chown -R 1001:0 dynamic-plugins-root
USER 1001
EXPOSE 8081
ENTRYPOINT ["/entrypoint.sh"]
