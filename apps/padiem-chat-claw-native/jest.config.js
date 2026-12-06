// @react-navigation v7 ships lib/module as ESM, so it must go through the
// babel transform like react-native itself does. Without this the single
// App smoke suite dies on "Unexpected token 'export'" before any assertion.
module.exports = {
  preset: '@react-native/jest-preset',
  setupFiles: [
    './node_modules/@react-native-documents/picker/jest/build/jest/setup.js',
  ],
  moduleNameMapper: {
    '^@react-native-async-storage/async-storage$':
      '@react-native-async-storage/async-storage/jest/async-storage-mock',
  },
  transformIgnorePatterns: [
    'node_modules/(?!((jest-)?@?react-native|@react-native(-community|-documents)?|@react-navigation)/)',
  ],
};
