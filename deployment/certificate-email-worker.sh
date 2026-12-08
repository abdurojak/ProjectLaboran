#!/bin/sh
set -eu
exec 9>/home/labhub/.labhub-certificate-email.lock
flock -n 9 || exit 0
while true; do
    (
        cd /home/labhub/project
        /home/labhub/venv-certificate-54807b3/bin/python manage.py retry_certificate_emails
    ) >>/home/labhub/certificate-emails.log 2>&1 || true
    sleep 300
done
