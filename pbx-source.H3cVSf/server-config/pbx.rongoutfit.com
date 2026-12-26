server {
    listen 80;
    listen [::]:80;

    server_name pbx.rongoutfit.com;

    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;

    server_name pbx.rongoutfit.com;

    ssl_certificate /etc/letsencrypt/live/pbx.rongoutfit.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/pbx.rongoutfit.com/privkey.pem;

    include /etc/letsencrypt/options-ssl-nginx.conf;
    ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;

    location = /ws {
        proxy_pass http://127.0.0.1:8088/ws;

        proxy_http_version 1.1;

        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;

        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_buffering off;
    }

    location / {
        return 404;
    }
}