FROM python:3.12-slim
WORKDIR /srv/runloom
RUN --mount=type=bind,source=.,target=/context pip install $(if test -d /context/wheels; then echo "--no-index --find-links=/context/wheels"; fi) --no-cache-dir fastapi==0.141.1 uvicorn==0.52.1
COPY --chmod=0755 static/* ./static/
COPY --chmod=0644 goal_tracking.py product_model.py program.py self_loop.py review_scorecard.py issue_intake.py dispatch.py self_scope.py queue_ops.py leases.py verdicts.py submissions.py api_policy.py dashboard_history.py route_policy.py release_admission.py app.py ledger.py monitoring.py delivery.py diagnostics.py web_policy.py index.html coordinator.py board_http.py adapter_io.py command_policy.py project_access.py redaction.py independent_review.py notify.py go_review.py evolution.py ./
ENV DATA=/data PYTHONDONTWRITEBYTECODE=1
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8000"]
