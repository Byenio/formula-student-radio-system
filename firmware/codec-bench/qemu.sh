#!/bin/sh
# Runs codec-bench-qemu in 8 emulators at once and joins their output:
#     ./qemu.sh build/RelWithDebInfo/codec-bench-qemu.elf > out.txt
# Set QEMU if qemu-system-arm is not on the PATH. Checks that the codecs run and
# gives their stack and state sizes; QEMU has no cycle counter, times read 0.
QEMU=${QEMU:-qemu-system-arm}
T=$(mktemp -d) || exit 1
trap 'rm -r "$T"' EXIT
for k in 0 1 2 3 4 5 6 7; do
    $QEMU -M netduinoplus2 -nographic -monitor none -serial none \
        -semihosting-config enable=on,target=native,arg=bench,arg=$k/8 \
        -kernel "$1" > "$T/$k" 2>&1 &
    eval "p$k=$!"
done
bad=0
for k in 0 1 2 3 4 5 6 7; do eval "wait \$p$k" || bad=1; done
grep -ahE '^[BC],' "$T/0"
grep -ahvE '^[BCE],' "$T"/?
grep -ahE '^E,' "$T/0"
exit $bad
