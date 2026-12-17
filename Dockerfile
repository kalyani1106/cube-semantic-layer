
FROM cubejs/cube:v1.8.3

WORKDIR /cube/conf

COPY cube.js ./cube.js
COPY model ./model
COPY staged_models ./staged_models

ENV NODE_ENV=production
ENV CUBEJS_DEV_MODE=false

EXPOSE 4000
