# Host light/dark preference; the container can't detect it itself. GNOME/GTK via gsettings, KDE via kdeglobals.
KDEGLOBALS=$(or $(XDG_CONFIG_HOME),$(HOME)/.config)/kdeglobals
HOST_THEME=$(shell { gsettings get org.gnome.desktop.interface color-scheme; gsettings get org.gnome.desktop.interface gtk-theme; grep -Ei '^(ColorScheme|LookAndFeelPackage)=' "$(KDEGLOBALS)"; } 2>/dev/null | grep -qi dark && echo dark || echo light)
VER=$(shell grep __version__ negar_gui/constants.py|cut -d= -f2|tr -d '\" ')

HAS_UV := $(shell command -v uv >/dev/null 2>&1 && echo 1)
PKG_TOOL := $(if $(HAS_UV),uv pip,pip)
# uv caches the PyPI index for a while, so a version published minutes ago is "not found" without a refresh
PKG_FRESH := $(if $(HAS_UV),--refresh,--no-cache-dir)
BUILD_TOOL := $(if $(HAS_UV),uv build,python -m build)
TWINE := $(if $(HAS_UV),uvx twine,twine)

VENV:=$(shell echo "$${VIRTUAL_ENV-}")
NEGAR:=$(if $(VENV),$(VIRTUAL_ENV)/bin/negar-gui,$(HOME)/.local/bin/negar-gui)
APP_DESKTOP:=$(HOME)/.local/share/applications/negar.desktop
APP_MAC:=$(HOME)/Applications/Negar.app

.ONESHELL:

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-20s\033[0m %s\n", $$1, $$2}'

ver: ## Show the version number
	@echo negar-gui, Ver. $(VER)

.PHONY: install-desktop-file
install-desktop-file: ## Add Negar to the app launcher (GNOME/KDE desktop entry, or ~/Applications/Negar.app on macOS)
ifeq ($(shell uname -s),Darwin)
	@echo "Generating $(APP_MAC) ..."
	mkdir -p $(APP_MAC)/Contents/MacOS $(APP_MAC)/Contents/Resources negar.iconset
	for s in 16 32 64 128 256 512; do sips -z $$s $$s negar_gui/resources/icons/logo.png --out negar.iconset/icon_$${s}x$${s}.png >/dev/null; done
	iconutil -c icns negar.iconset -o $(APP_MAC)/Contents/Resources/negar.icns
	printf '#!/bin/sh\nexec "%s" "$$@"\n' "$(NEGAR)" > $(APP_MAC)/Contents/MacOS/negar
	chmod +x $(APP_MAC)/Contents/MacOS/negar
	cat <<EOF > $(APP_MAC)/Contents/Info.plist
	<?xml version="1.0" encoding="UTF-8"?>
	<plist version="1.0"><dict>
	<key>CFBundleName</key><string>Negar</string>
	<key>CFBundleIdentifier</key><string>io.github.javadr.negar-gui</string>
	<key>CFBundleExecutable</key><string>negar</string>
	<key>CFBundleIconFile</key><string>negar</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>CFBundleVersion</key><string>$(VER)</string>
	</dict></plist>
	EOF
	@$(RM) -r negar.iconset
	@echo "Done: find Negar in Launchpad/Spotlight (negar-gui is expected at $(NEGAR))."
else
	@mkdir -p $(HOME)/.local/share/icons $(dir $(APP_DESKTOP))
	@cp negar_gui/resources/icons/logo.png $(HOME)/.local/share/icons/negar.png
	@echo "Generating the desktop file..."
	cat <<EOF > $(APP_DESKTOP).tmp
	[Desktop Entry]
	Name=Negar
	Name[fa]=نگار
	Keywords=Negar;نگار;Persian;فارسی;
	Exec=$(NEGAR)
	Icon=negar
	StartupWMClass=negar
	Version=1.5
	Hidden=false
	Terminal=false
	Type=Application
	Categories=Utility;
	Comment=Graphical User Interface for Negar -- Persian Text Editor
	EOF
	mv $(APP_DESKTOP).tmp $(APP_DESKTOP)
	@chmod +x $(APP_DESKTOP)
	@# KDE caches its menu; GNOME needs nothing
	@command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || command -v kbuildsycoca5 >/dev/null 2>&1 && kbuildsycoca5 >/dev/null 2>&1 || true
	@echo "Desktop file generated successfully."
endif

.PHONY: uninstall
uninstall: ## Uninstall negar-gui
	@echo "Uninstalling negar-gui ..."
	@$(PKG_TOOL) uninstall negar-gui
	@echo "Removing the launcher entry and its icon ..."
	rm -fv $(APP_DESKTOP) $(HOME)/.local/share/icons/negar.png
	$(RM) -r $(APP_MAC)
	@echo "Launcher entry removed successfully."

FONT_URL = https://raw.githubusercontent.com/mallahyari/ghalatyab/main
ZIR_O_ZEBAR_URL = https://raw.githubusercontent.com/mallahyari/zir-o-zebar/main/docs/fonts
FONT_DIR = negar_gui/resources/fonts

.PHONY: update-font
update-font: ## Download the latest Ghalatyab Notes and Zir o Zebar fonts (every build runs this)
	curl -fsSL --fail-early --create-dirs $(FONT_URL)/fonts/GhalatyabNotes-Regular.ttf -o $(FONT_DIR)/GhalatyabNotes-Regular.ttf $(FONT_URL)/OFL.txt -o $(FONT_DIR)/OFL.txt \
	$(ZIR_O_ZEBAR_URL)/ZirOZebar-Regular.ttf -o $(FONT_DIR)/ZirOZebar-Regular.ttf \
	$(ZIR_O_ZEBAR_URL)/ZirOZebarLatin-Regular.ttf -o $(FONT_DIR)/ZirOZebarLatin-Regular.ttf

setup: ver update-font ## Build source and wheel distribution packages
	$(BUILD_TOOL)

.PHONY: install-dev
install-dev: install-desktop-file update-font ## Install negar-gui locally in editable/development mode
	@$(PKG_TOOL) install -e .

.PHONY: install-pypi
install-pypi: ver install-desktop-file ## Install negar-gui from PyPI using the current version
	@$(PKG_TOOL) install $(PKG_FRESH) negar-gui==$(VER)

.PHONY: publish-pypi
publish-pypi: setup ## Publish the package to PyPI
	$(TWINE) upload "dist/negar_gui-$(VER).tar.gz"

.PHONY: publish-testpypi
publish-testpypi: setup ## Publish the package to TestPyPI
	$(TWINE) upload -r testpypi "dist/negar_gui-$(VER).tar.gz"

upload: setup publish-pypi publish-testpypi ## Publish the package to both PyPI and TestPyPI

.PHONY: compile-nuitka
compile-nuitka: setup ver ## Build a standalone binary with nuitka3
	nuitka3 negar_gui/main.py --standalone --onefile --linux-onefile-icon=negar_gui/resources/icons/logo.png \
	--enable-plugin=pyqt5 --nofollow-import-to=tkinter --lto=no \
	-o dist/negar-gui-v$(VER).bin \
	--output-dir=dist --remove-output \
	--include-data-file=.negar/lib/python3.12/site-packages/pyuca/allkeys-9.0.0.txt=pyuca/allkeys-9.0.0.txt \
	--include-data-file=.negar/lib/python3.12/site-packages/negar/data/untouchable.dat=negar/data/untouchable.dat
	ls -lh dist

# Tesseract language data bundled into the exe for the screen reader (tessdata_fast keeps it small)
TESSDATA ?= /usr/share/tessdata

# Tiny Ava voice bundled into the exe for Read Aloud (no torch-based voice is)
TINYAVA_HF = https://huggingface.co/mehdi-hf/tiny-ava/resolve/3640815e1b1b428421b48f4a4b760e678f27dd39/onnx/
TINYAVA_GH = https://raw.githubusercontent.com/mallahyari/tiny-ava/e980a0c3e777c5a05566f32d86349985beef2255/demo/assets/g2p/

tinyava-bundle:
	mkdir -p $@
	for f in tiny-ava-v2.onnx tiny-ava-v2.json; do curl -fsSL $(TINYAVA_HF)$$f -o $@/$$f; done
	for f in g2p_encoder.onnx g2p_decoder.onnx; do curl -fsSL $(TINYAVA_GH)$$f -o $@/$$f; done
	curl -fsSL $(TINYAVA_GH)../lexicon_en.tsv -o $@/lexicon_en.tsv

.PHONY: compile-pyinstaller
compile-pyinstaller: setup ver tinyava-bundle ## Build a standalone binary with PyInstaller
	@rm build/gui/ -rfv
	pyinstaller -p negar_gui --onefile --windowed --clean -i"negar_gui/resources/icons/logo.ico" \
	--collect-data pyuca --collect-data qdarktheme --noupx negar_gui/main.py -n negar-gui-v$(VER) \
	--add-data negar_gui/resources/ts/fa.qm:ts \
	--add-data negar_gui/resources/help:help \
	--add-data negar_gui/resources/fonts:fonts \
	--add-data tinyava-bundle:tinyava \
	--exclude-module torch --exclude-module pocket_tts --exclude-module chatterbox --exclude-module huggingface_hub \
	--add-data ../python-negar/negar/data/untouchable.dat:negar/data \
	--add-binary "$$(command -v tesseract):tesseract" \
	$$(ldd "$$(command -v tesseract)" | awk '/=> \// && $$3 !~ /\/(libc|libm|libpthread|libdl|librt|libresolv)\.so/ {print "--add-binary " $$3 ":tesseract"}') \
	$(foreach l,fas eng deu,--add-data $(TESSDATA)/$(l).traineddata:tesseract/tessdata)
	ls -lh dist

.PHONY: update-translations
update-translations: ver ## Update and compile Qt translation files using PyQt tools
	pylupdate5 -verbose negar_gui/ui/Ui_mwin.py -ts negar_gui/resources/ts/fa-uimwin.ts
	pylupdate5 -verbose negar_gui/ui/Ui_uwin.py -ts negar_gui/resources/ts/fa-uiuwin.ts
	pylupdate5 -verbose negar_gui/ui/Ui_hwin.py -ts negar_gui/resources/ts/fa-uihwin.ts
	lupdate negar_gui/ui/provider.ui negar_gui/ui/promptedit.ui negar_gui/ui/prompts.ui negar_gui/ui/usage.ui negar_gui/ui/about.ui negar_gui/ui/help.ui -ts negar_gui/resources/ts/fa-uidialogs.ts
	pylupdate5 -verbose negar_gui/main.py negar_gui/dialogs.py -ts negar_gui/resources/ts/fa-main.ts
	lrelease negar_gui/resources/ts/fa-*.ts -qm negar_gui/resources/ts/fa.qm

.PHONY: compile-resources
compile-resources: ver ## Compile the Qt resource file using PyQt tools
	pyrcc5 negar_gui/resources/resource.qrc -o negar_gui/resources/resource_rc.py
	sed "s/PyQt5/PyQt6/g" -i negar_gui/resources/resource_rc.py

.PHONY: compile-ui
compile-ui: ver ## Convert Qt UI files to Python scripts using PyQt6
	pyuic6 negar_gui/ui/mwin.ui -xo negar_gui/ui/Ui_mwin.py
	pyuic6 negar_gui/ui/uwin.ui -xo negar_gui/ui/Ui_uwin.py
	pyuic6 negar_gui/ui/hwin.ui -xo negar_gui/ui/Ui_hwin.py
	pyuic6 negar_gui/ui/provider.ui -xo negar_gui/ui/Ui_provider.py
	pyuic6 negar_gui/ui/promptedit.ui -xo negar_gui/ui/Ui_promptedit.py
	pyuic6 negar_gui/ui/prompts.ui -xo negar_gui/ui/Ui_prompts.py
	pyuic6 negar_gui/ui/usage.ui -xo negar_gui/ui/Ui_usage.py
	pyuic6 negar_gui/ui/about.ui -xo negar_gui/ui/Ui_about.py
	pyuic6 negar_gui/ui/help.ui -xo negar_gui/ui/Ui_help.py

.PHONY: compile-resources-pyside2
compile-resources-pyside2: ver ## Compile the Qt resource file using PySide2 tools
	pyside2-rcc negar_gui/resources/resource.qrc -o negar_gui/resources/resource_rc.py

.PHONY: compile-ui-pyside2
compile-ui-pyside2: ver ## Convert Qt UI files to Python scripts using PySide2
	pyside2-uic --from-imports negar_gui/ui/mwin.ui -o negar_gui/ui/Ui_mwin.py
	pyside2-uic --from-imports negar_gui/ui/uwin.ui -o negar_gui/ui/Ui_uwin.py

.PHONY: update-translations-pyside2
update-translations-pyside2: ver ## Update and compile Qt translation files using PySide2 tools
	pyside2-lupdate -verbose negar_gui/ui/Ui_mwin.py -ts negar_gui/resources/ts/fa-uimwin.ts
	pyside2-lupdate -verbose negar_gui/ui/Ui_uwin.py -ts negar_gui/resources/ts/fa-uiuwin.ts
	pyside2-lupdate -verbose negar_gui/main.py -ts negar_gui/resources/ts/fa-main.ts
	pyside2-lrelease negar_gui/resources/ts/fa-*.ts -qm negar_gui/resources/ts/fa.qm

.PHONY: docker-build
docker-build: update-font ## Build the Docker image
	docker build -t negar-gui:latest -t negar-gui:$(VER) .

.PHONY: docker-run
docker-run: ## Run the Docker container (auto-detects Wayland / X11)
	$(if $(WAYLAND_DISPLAY),\
		docker run --rm \
			-e QT_QPA_PLATFORM=wayland \
			-e NEGAR_HOST_THEME=$(HOST_THEME) \
			-e XDG_RUNTIME_DIR \
			-e WAYLAND_DISPLAY \
			-v $(XDG_RUNTIME_DIR)/$(WAYLAND_DISPLAY):$(XDG_RUNTIME_DIR)/$(WAYLAND_DISPLAY) \
			--device /dev/dri \
			-v $(HOME)/.config/negar-gui:/home/negar/.config/negar-gui \
			negar-gui:latest,\
		$(if $(DISPLAY),\
			docker run --rm \
				-e DISPLAY \
				-e NEGAR_HOST_THEME=$(HOST_THEME) \
				-v /tmp/.X11-unix:/tmp/.X11-unix \
				-v $(HOME)/.config/negar-gui:/home/negar/.config/negar-gui \
				negar-gui:latest,\
			@echo "No display server detected (set DISPLAY for X11 or WAYLAND_DISPLAY for Wayland)"))

.PHONY: docker-push
docker-push: docker-build ## Tag and push the Docker image to Docker Hub
	@[ -n "$(DOCKER_USER)" ] || { echo "Usage: make docker-push DOCKER_USER=<your-dockerhub-username>" >&2; exit 1; }
	docker tag negar-gui:latest $(DOCKER_USER)/negar-gui:latest
	docker tag negar-gui:latest $(DOCKER_USER)/negar-gui:$(VER)
	docker push $(DOCKER_USER)/negar-gui:latest
	docker push $(DOCKER_USER)/negar-gui:$(VER)

clean: ver ## Clean build artifacts
	@rm negar_gui.egg-info/ -rfv
	@rm build/ -rfv
	@rm dist/ -rfv
	@rm gui.build/ -rfv
	@rm gui.dist/ -rfv
	@rm negar*.spec -rfv
	@find . -name __pycache__ -type d -not -path './.venv/*' -prune -exec rm -rfv {} +

# Backward-compat aliases
.PHONY: generate_desktop_file lins pins upypi utest nuCompile piCompile
.PHONY: trans res ui sres sui strans
generate_desktop_file: install-desktop-file
lins: install-dev
pins: install-pypi
upypi: publish-pypi
utest: publish-testpypi
nuCompile: compile-nuitka
piCompile: compile-pyinstaller
trans: update-translations
res: compile-resources
ui: compile-ui
sres: compile-resources-pyside2
sui: compile-ui-pyside2
strans: update-translations-pyside2
