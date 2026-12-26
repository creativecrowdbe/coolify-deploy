FROM alpine:3.22
RUN apk add --no-cache ca-certificates curl jq
COPY --chmod=755 deploy.sh /bin/deploy.sh
ENTRYPOINT ["/bin/deploy.sh"]
