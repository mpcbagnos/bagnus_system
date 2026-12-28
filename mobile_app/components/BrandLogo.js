import React, { useEffect, useState } from 'react';
import { Image, StyleSheet, View } from 'react-native';

const LOCAL_LOGO = require('../assets/app-logo.png');

/**
 * Production boot/login always paint one complete Bagnos seal.
 * The bundled asset shows immediately. A remote store logo replaces it
 * only after that file has loaded, so two seals never stack or crop.
 */
export default function BrandLogo({
  uri,
  style,
  accessibilityLabel = 'Store logo',
}) {
  const remoteUri = uri != null ? String(uri).trim() : '';
  const [useRemote, setUseRemote] = useState(false);

  useEffect(() => {
    setUseRemote(false);
    if (!remoteUri) return undefined;

    let cancelled = false;
    Image.prefetch(remoteUri)
      .then((ok) => {
        if (!cancelled && ok !== false) setUseRemote(true);
      })
      .catch(() => {
        if (!cancelled) setUseRemote(false);
      });

    return () => {
      cancelled = true;
    };
  }, [remoteUri]);

  return (
    <View
      style={[styles.wrap, style]}
      accessibilityRole="image"
      accessibilityLabel={accessibilityLabel}
    >
      <Image
        source={useRemote ? { uri: remoteUri } : LOCAL_LOGO}
        style={styles.logo}
        resizeMode="contain"
        onError={() => setUseRemote(false)}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    width: 140,
    height: 140,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: 'transparent',
  },
  logo: {
    position: 'absolute',
    top: 0,
    right: 0,
    bottom: 0,
    left: 0,
  },
});
