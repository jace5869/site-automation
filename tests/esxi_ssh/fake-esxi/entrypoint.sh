#!/bin/sh
/etc/init.d/hostd start
exec /usr/sbin/sshd -D -e
