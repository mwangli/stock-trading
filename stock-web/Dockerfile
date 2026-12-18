# AI_GENERATE_START ----------

FROM nginx:1.27-alpine

COPY stock-web/nginx.conf /etc/nginx/conf.d/default.conf
COPY stock-web/dist/ /usr/share/nginx/html/
RUN chmod -R u=rwX,go=rX /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=5 \
    CMD wget -qO- http://127.0.0.1/ >/dev/null || exit 1
# AI_GENERATE_END ----------
