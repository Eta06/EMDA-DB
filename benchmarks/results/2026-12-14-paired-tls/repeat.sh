set -eu
sed -e 's/64 << 20/256 << 20/g' \
    -e 's/range(4096)/range(16384)/' \
    -e 's/for profile in .*/for profile in (("ordinary",) if size == 64 else ("economy",)):/' \
    -e 's/"AB" if i % 4 in (0, 3) else "BA"/"BA" if i % 4 in (0, 3) else "AB"/' \
    compare.py >repeat.py
sed -e 's/mkdir scratch/mkdir -p scratch/' -e 's/compare.py/repeat.py/' run.sh >long.sh
sh long.sh
