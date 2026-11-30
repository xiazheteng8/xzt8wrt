# Repackage the target installation tree from the matching build cache.
# The normal dependency checks, package install rules and APK generation still run.
ifeq ($(DUMP),)
XZT_NODE_INSTALL_TREE:=$(TOPDIR)/.xzt8wrt-node/$(PKG_NAME)-v$(PKG_VERSION)
ifeq ($(wildcard $(XZT_NODE_INSTALL_TREE)/usr/bin/node),)
  $(error Cached Node.js installation tree does not match $(PKG_VERSION))
endif

define Build/Prepare
endef

define Build/Configure
endef

define Build/Compile
	@echo "Using cached target Node.js $(PKG_VERSION)"
endef

define Build/Install
	$(INSTALL_DIR) $(PKG_INSTALL_DIR)
	$(CP) $(XZT_NODE_INSTALL_TREE)/. $(PKG_INSTALL_DIR)/
endef
endif
