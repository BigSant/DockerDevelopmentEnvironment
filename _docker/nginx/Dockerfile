FROM nginx:alpine

ARG CONTAINER_USER=""
ARG CONTAINER_USERID=""
ARG CONTAINER_GROUP=""
ARG CONTAINER_GROUPID=""

RUN getent group ${CONTAINER_GROUPID} || addgroup --gid ${CONTAINER_GROUPID} ${CONTAINER_GROUP}
RUN id ${CONTAINER_USER} || adduser --system --no-create-home --disabled-password --uid ${CONTAINER_USERID} --ingroup ${CONTAINER_GROUP} ${CONTAINER_USER}

COPY /_docker/nginx/docs.conf /etc/nginx/conf.d/docs.conf
COPY /_docker/nginx/nginx.conf /etc/nginx/nginx.conf

RUN sed -i "s/user root;/user ${CONTAINER_USER};/g" /etc/nginx/nginx.conf
RUN touch /var/run/nginx.pid && chown -R ${CONTAINER_USER}:${CONTAINER_GROUP} /var/cache/nginx /var/run/nginx.pid

RUN mkdir -p /var/www/html
COPY /app /var/www/html
RUN chown -R ${CONTAINER_USER}:${CONTAINER_GROUP} /var/www/html/
RUN find /var/www/html/ -type d -exec chmod 755 {} +
RUN find /var/www/html/ -type f -exec chmod 644 {} +

USER ${CONTAINER_USER}
