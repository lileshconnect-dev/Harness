.PHONY: test eval ablate serve

test:
	pytest -v

eval:
	python -m harness.eval.runner --tasks harness/tasks/suite/starter_tasks.yaml --seeds 3 --output eval_report.json

ablate:
	python -m harness.eval.runner --tasks harness/tasks/suite/starter_tasks.yaml --seeds 3 --ablate --output ablation_report.json

serve:
	uvicorn harness.api.main:app --host 127.0.0.1 --port 8000 --reload
