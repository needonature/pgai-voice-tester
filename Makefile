.PHONY: install doctor call batch scenarios test tunnel

install:          ## one-time setup
	uv sync

doctor:           ## preflight: creds, ffmpeg, tunnel, scenarios
	uv run pgai doctor

tunnel:           ## public ingress for Twilio -> put the hostname in .env
	cloudflared tunnel --url http://localhost:$${PORT:-8080}

call:             ## make call SCENARIO=01
	uv run pgai call $(SCENARIO) $(if $(PROMPT),--prompt $(PROMPT),)

batch:            ## run every scenario, one call at a time
	uv run pgai batch $(if $(PROMPT),--prompt $(PROMPT),)

scenarios:        ## list the test suite
	uv run pgai scenarios

test:
	uv run pytest -q
