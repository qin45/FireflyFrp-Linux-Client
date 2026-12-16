VERSION := $(shell sed -n 's/^__version__ = "\(.*\)"$$/\1/p' src/fireflyfrp/version.py)

.PHONY: test stage deb rpm frpc clean

test:
	PYTHONPATH=src:. python3 -m unittest discover -s tests

stage:
	bash packaging/stage.sh

deb:
	bash packaging/build-deb.sh

rpm:
	bash packaging/build-rpm.sh

frpc:
	bash scripts/build-frpc.sh

clean:
	rm -rf build dist
