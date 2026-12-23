# ai-ctx: install into PREFIX (default /usr/local) and run the test suite.
PREFIX ?= /usr/local
LIBDIR ?= $(PREFIX)/lib/ai-ctx
BINDIR ?= $(PREFIX)/bin

.PHONY: install test lint

install:
	install -d $(DESTDIR)$(LIBDIR)/lib $(DESTDIR)$(BINDIR)
	install -m 755 ai-ctx.sh $(DESTDIR)$(LIBDIR)/ai-ctx.sh
	install -m 755 lib/*.py $(DESTDIR)$(LIBDIR)/lib/
	ln -sf $(LIBDIR)/ai-ctx.sh $(DESTDIR)$(BINDIR)/ai-ctx

test:
	tests/run-tests.sh

lint:
	shellcheck ai-ctx.sh tests/run-tests.sh
	python3 -m py_compile lib/*.py tests/*.py
