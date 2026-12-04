#!/bin/sh
[ -f /etc/vmware/fake-uuid ] || echo "00000000-0000-0000-0000-000000000000" > /etc/vmware/fake-uuid
/etc/init.d/rhttpproxy start
exec /usr/sbin/sshd -D -e
