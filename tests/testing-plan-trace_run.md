# Testing plan: trace_run.sh

Manual test of `tools/trace_run.sh` (see [trace_run.sh docs](../docs/tools/repository/96-90-trace_run.md) for usage). It needs Python >= 3.12, `zip`/`unzip`, GnuPG, and Internet access for the signing stage. Everything happens in a throwaway folder; no real data, key or server is needed.

## 1. Fixtures

```bash
W=$(mktemp -d); TOOL=$PWD/tools/trace_run.sh
mkdir -p $W/dep/code $W/dep/data/restricted $W/srv/restricted/sub $W/home $W/case
cat > $W/dep/code/run.sh <<'EOF'
set -e
mkdir -p ../results ../built
ls ../data/restricted > ../results/listing.txt
echo secret > ../built/wide.dta
echo table > ../results/t1.tex
EOF
(cd $W/dep && find . -type f -print0 | sort -z | xargs -0 sha256sum > $W/manifest.sha256 && zip -qr $W/dep.zip .)
echo "r-$RANDOM" > $W/srv/restricted/a.rds; echo q > $W/srv/restricted/sub/b.dta
cat > $W/case/trace.conf <<EOF
TRACE_PROJ=999999
TRACE_MANIFEST=$W/manifest.sha256
TRACE_WORKDIR=code
TRACE_RUN="bash run.sh"
TRACE_RESTRICTED=("$W/srv/restricted|data/restricted")
TRACE_KEEP_REGEX='^\./results/'
EOF
export HOME=$W/home PROJBASE=$W/work TRS_ENV=$W/trs-env
cd $W/case
```

The ZIP contains `data/restricted` as an empty placeholder folder, as deposits often do.

## 2. Server stages

```bash
bash $TOOL setup
bash $TOOL keygen; sed -i 's/CHANGE_ME/test/g' $HOME/trs.jsonld
bash $TOOL init $W/dep.zip
bash $TOOL provision
bash $TOOL run
cat $PROJBASE/trace-state/restricted_changed.*     # expect: 0 0 0
bash $TOOL redact                                  # expect: the link and ./built/wide.dta, not results/
bash $TOOL redact --apply
bash $TOOL finalize                                # expect: 7 arrangements, final one verified ✓
ls $W/srv/restricted                               # expect: a.rds sub (untouched)
```

Check also:

- `init` again: refused (the deposit folder already exists).
- A fresh `PROJBASE`, with a file changed in `$W/dep` before zipping: `init` refuses ("deposit differs").
- A fresh `PROJBASE`, with a stray file in the placeholder folder of the ZIP: `provision` refuses ("not an empty folder").
- A fresh `PROJBASE`, with `run.sh` writing into `../data/restricted`: `restricted_changed.run` is `1`, and `finalize` records "restricted inputs CHANGED".
- No plain SHA-256 of `$W/srv/restricted/*` appears in the TRO: `for f in $(find $W/srv/restricted -type f); do grep -c $(sha256sum $f | cut -c1-64) $PROJBASE/tro-*.jsonld; done` prints only `0`.

## 3. Signing stage

With a throwaway key:

```bash
export GNUPGHOME=$W/gnupg GPG_HOME=$W/gnupg; mkdir -m 700 $GNUPGHOME
gpg --batch --pinentry-mode loopback --passphrase testpw --quick-gen-key "Test <test@example.org>" ed25519 sign 1d
export GPG_PASSPHRASE=testpw GPG_FINGERPRINT=$(gpg --list-keys --with-colons | awk -F: '/^fpr/{print $10; exit}')
mkdir $W/local && cp $PROJBASE/tro-*.jsonld $PROJBASE/package-final.zip $W/local/ && cd $W/local
bash $TOOL sign tro-*.jsonld package-final.zip
```

Expect `Signature: OK`, `Verification: OK`, two ✓ lines, and `tro-*-package.zip` holding the package and the `.jsonld`, `.sig` and `.tsr`.
