include $(TOPDIR)/rules.mk

PKG_NAME:=luci-app-hkzd
PKG_VERSION:=1.0.0
PKG_RELEASE:=1

include $(INCLUDE_DIR)/package.mk

define Package/luci-app-hkzd
  SECTION:=luci
  CATEGORY:=LuCI
  SUBMENU:=3. Applications
  TITLE:=HKZD HK-B6A to Home Assistant MQTT bridge
  URL:=https://github.com/Mirer-1352/luci-app-hkzd
  PKGARCH:=all
  DEPENDS:=+luci-base +rpcd-mod-file +python3-light +python3-codecs +python3-ctypes +python3-openssl
endef

define Package/luci-app-hkzd/description
  Observe HK-B6A air monitor reports on a LAN interface and publish
  six sensor readings via MQTT with Home Assistant Discovery.
endef

define Package/luci-app-hkzd/conffiles
/etc/config/hkzd
endef

define Build/Compile
endef

define Package/luci-app-hkzd/install
	$(INSTALL_DIR) $(1)/etc/config $(1)/etc/init.d $(1)/usr/lib/hkzd
	$(INSTALL_CONF) ./root/etc/config/hkzd $(1)/etc/config/hkzd
	$(INSTALL_BIN) ./root/etc/init.d/hkzd $(1)/etc/init.d/hkzd
	$(INSTALL_DATA) ./root/usr/lib/hkzd/*.py $(1)/usr/lib/hkzd/
	$(INSTALL_DIR) $(1)/usr/share/luci/menu.d $(1)/usr/share/rpcd/acl.d
	$(INSTALL_DATA) ./root/usr/share/luci/menu.d/luci-app-hkzd.json $(1)/usr/share/luci/menu.d/
	$(INSTALL_DATA) ./root/usr/share/rpcd/acl.d/luci-app-hkzd.json $(1)/usr/share/rpcd/acl.d/
	$(INSTALL_DIR) $(1)/www/luci-static/resources/view
	$(INSTALL_DATA) ./htdocs/luci-static/resources/view/hkzd.js $(1)/www/luci-static/resources/view/
endef

define Package/luci-app-hkzd/postinst
#!/bin/sh
[ -n "$${IPKG_INSTROOT}" ] || {
	chmod 600 /etc/config/hkzd
	rm -f /tmp/luci-indexcache.*
	/etc/init.d/rpcd reload 2>/dev/null
}
exit 0
endef

$(eval $(call BuildPackage,luci-app-hkzd))
