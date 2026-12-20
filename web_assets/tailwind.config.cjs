module.exports = {
    content: [
        '../apps/*/templates/**/*.html',
        '../apps/*/static/**/*.js',
        '!../apps/core/static/core/vendor/**',
        '../apps/*/*.py',
    ],
    theme: {
        extend: {
            colors: {
                brand: {
                    50: '#eefcfb',
                    100: '#d5f5f3',
                    200: '#afebe8',
                    300: '#79d9d7',
                    400: '#42c0c4',
                    500: '#20a4ab',
                    600: '#13838c',
                    700: '#116971',
                    800: '#11545b',
                    900: '#11474d'
                }
            },
            boxShadow: {
                soft: '0 18px 45px rgba(17, 71, 77, 0.10)'
            }
        }
    }
};
