# Shortcuts for ./timefold-fsm, which needs uv or Docker.

.PHONY: help connect doctor provision seed plan apply accept button views uninstall test install

help:            ## Show this help
	@grep -E '^[a-z-]+:.*?##' $(MAKEFILE_LIST) | sed 's/:.*##/\t/' | column -t -s "$$(printf '\t')"

connect:         ## Open a tunnel, set up Odoo, and run the receiver
	./timefold-fsm connect

doctor:          ## Check the connection and show the next steps
	./timefold-fsm doctor

provision:       ## Add the x_timefold_* fields to Odoo
	./timefold-fsm provision

seed:            ## Add a demo field service operation to an empty Odoo
	./timefold-fsm seed

plan:            ## Show a route plan            make plan DATE=2026-09-02
	./timefold-fsm plan --date $(DATE)

apply:           ## Write the proposal to Odoo   make apply DATE=2026-09-02
	./timefold-fsm plan --date $(DATE) --apply

accept:          ## Accept the proposals         make accept DATE=2026-09-02
	./timefold-fsm accept --date $(DATE) --yes

button:          ## Point Odoo at a receiver     make button URL=https://receiver.example.com
	./timefold-fsm button --url $(URL)

views:           ## Add the proposal, the buttons, and the menu to the Planning views
	./timefold-fsm views

uninstall:       ## Remove the views, the actions, and the fields from Odoo
	./timefold-fsm uninstall --yes

test:            ## Run the tests
	uv run pytest -q

install:         ## Optional: put timefold-fsm on your PATH
	uv tool install --editable .
