.PHONY: generate check preview clean

generate:
	python scripts/codegen.py

check:
	python scripts/verify_build.py
	python -m pytest

preview:
	python -m http.server 8000 --directory frontend

clean:
	python scripts/clean_build.py --safe
