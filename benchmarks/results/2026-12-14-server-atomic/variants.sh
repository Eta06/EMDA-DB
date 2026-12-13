set -eu
sed -e 's/(4096, 64)/(64, 4096)/' -e 's/"AB" if i % 4 in (0, 3) else "BA"/"BA" if i % 4 in (0, 3) else "AB"/' compare.py >reverse.py
sed -e 's/(4096, 64)/(4096,)/' -e 's/data_log_bytes=16/data_log_bytes=64/' -e 's/range(2048)/range(8192)/' -e 's/range(8)/range(12)/' -e 's/for profile in .*/for profile in ("ordinary",):/' compare.py >tail.py
for variant in reverse tail; do
    rmdir scratch
    sed "s/compare.py/$variant.py/" run.sh >"$variant.sh"
    sh "$variant.sh" >"$variant.json"
done
