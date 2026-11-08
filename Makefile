.PHONY: help up start stop down restart reset status logs build config testnet test lint quality scan

help:
	@./qscctl help

up start:
	@./qscctl up

stop:
	@./qscctl stop

down:
	@./qscctl down

restart:
	@./qscctl restart

reset:
	@./qscctl reset

status:
	@./qscctl status

logs:
	@./qscctl logs

build:
	@./qscctl build

config:
	@./qscctl config

testnet:
	@./qscctl testnet

test:
	PYTHONPATH=src pytest tests/core tests/services -q -o addopts="" -p no:cacheprovider

lint:
	ruff check --config ruff.toml .

quality: lint
	mypy --config-file mypy.ini
	buf lint

scan:
	@deploy/security/scan_image.sh
