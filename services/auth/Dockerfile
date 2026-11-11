FROM node:22-alpine AS dependencies
WORKDIR /app
# bcrypt có native extension; hỗ trợ cả fallback build từ source.
RUN apk add --no-cache python3 make g++
COPY package.json package-lock.json ./
RUN npm ci --omit=dev

FROM node:22-alpine
ENV NODE_ENV=production
WORKDIR /app
COPY --from=dependencies /app/node_modules ./node_modules
COPY package.json package-lock.json ./
COPY src ./src
EXPOSE 3001
CMD ["node", "src/server.js"]
