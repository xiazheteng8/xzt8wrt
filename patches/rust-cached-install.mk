# The matching Rust toolchain (including the OpenWrt target standard library)
# was built by the host recipe in the dedicated workflow job.
ifndef DUMP
define Host/Prepare
endef

define Host/Configure
endef

define Host/Compile
	test -x $(STAGING_DIR)/host/bin/rustc
	@echo "Using cached Rust host toolchain $(PKG_VERSION)"
endef

define Host/Install
	test -x $(STAGING_DIR)/host/bin/cargo
endef
endif
