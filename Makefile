PYTHON ?= python3
.PHONY: check
check:
	ANSIBLE_ROLES_PATH=.. ansible-playbook -i localhost, tests/play.yml --syntax-check
	$(PYTHON) -m unittest discover -s tests
	PYTHONPATH=. $(PYTHON) tests/sandbox.py
