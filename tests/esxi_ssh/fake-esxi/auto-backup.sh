#!/bin/sh
# The fake /sbin/auto-backup.sh: ESXi saves the files of /etc with the sticky bit into the bootbank's state.tgz; here they
# are tarred into /bootbank/state.tgz (the test looks for the staged key in it).
cd / && find etc -type f -perm -1000 2>/dev/null | tar czf /bootbank/state.tgz -T - 2>/dev/null
