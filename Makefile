.PHONY: install test demo calibrate run mailer ui seed-ui clean

install:
	python3 -m pip install -r requirements-dev.txt

test:
	python3 -m pytest

demo:
	python3 scripts/demo.py

calibrate:
	python3 scripts/calibrate.py

run:
	python3 -m uvicorn app.main:app --reload --port 8000

mailer:
	python3 -m uvicorn app.mailer:app --port 8001

seed-ui:
	python3 scripts/seed_ui_demo.py

ui:
	python3 -m uvicorn app.ui_api:app --port 8099

clean:
	rm -rf var out .pytest_cache __pycache__ app/__pycache__ tests/__pycache__
