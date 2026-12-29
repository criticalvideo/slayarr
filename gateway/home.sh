#!/bin/sh
# The server's address at home, over https: a small gateway in front of the main one, with the
# certificate Settings › Your server › Home traffic routing got (indexer/homevideo.py, docs/home-video.md). It waits until
# there is one, starts again when it's renewed, and stops when it's turned off.
dir=${HOMEVIDEO_DIR:-/data/homevideo} port=${HOME_PORT:-8443} main=${SITE_ADDRESS:-:8080}
case $main in :*) ;; *) exec sleep infinity ;; esac   # a domain of its own needs no tunnel, so nothing to go around
cat > /tmp/home.caddy <<END
{
	admin off
	auto_https disable_redirects
	# As in the Caddyfile: errors without the request's address or headers, which carry keys and play passes.
	log default {
		format filter {
			wrap console
			fields {
				request>uri delete
				request>headers delete
			}
		}
	}
}
https://:$port {
	tls $dir/fullchain.pem $dir/privkey.pem
	reverse_proxy 127.0.0.1$main {
		flush_interval -1
	}
}
END
stamp() { stat -Lc %Y:%i "$dir/fullchain.pem" 2>/dev/null; }
pid=
trap 'kill $pid 2>/dev/null; exit 0' TERM INT
while :; do
	was=$(stamp)
	if [ -n "$was" ]; then
		caddy run --config /tmp/home.caddy --adapter caddyfile &
		pid=$!
		while kill -0 $pid 2>/dev/null && [ "$(stamp)" = "$was" ]; do sleep 3 & wait $!; done
		kill $pid 2>/dev/null; wait $pid
	fi
	sleep 3 & wait $!
done
