
const globals = require("globals");

module.exports = [
    {
        files: ["tasks/static/tasks/js/**/*.js"],
        languageOptions: {
            ecmaVersion: "latest",
            sourceType: "script",
            globals: {
                ...globals.browser,

                // Functions shared between browser scripts
                getCSRFToken: "readonly",
                showToast: "readonly",
                saveAppState: "readonly",
                openProjectMenu: "readonly",
                toggleFavourite: "readonly",
                esc: "readonly",
                updatePageTitle: "readonly",
                refreshFavPageIfOpen: "readonly",
                renderProjectPage: "readonly",
                renderGroupPage: "readonly",
                renderFavouritesPage: "readonly",
                renderDashboardPage: "readonly",
                refreshGroupPageIfOpen: "readonly",
                openCreateTaskModal: "readonly",
                taskRowHTML: "readonly",
                toggleSelectAll: "readonly",
                loadHomeWidgets: "readonly",
                loadFavouriteProjects: "readonly",
                refreshProjectCardImg: "readonly",
                Chart: "readonly",
            },
        },
        rules: {
            "no-undef": "error",
            "no-unused-vars": [
                "warn",
                {
                    args: "none",
                    caughtErrors: "none",
                },
            ],
            "no-dupe-keys": "error",
            "no-unreachable": "error",
            "no-constant-condition": "warn",
        },
    },
    {
        files: ["tests/js/**/*.js"],
        languageOptions: {
            ecmaVersion: "latest",
            sourceType: "commonjs",
            globals: {
                ...globals.node,
            },
        },
        rules: {
            "no-undef": "error",
            "no-unused-vars": "warn",
            "no-dupe-keys": "error",
            "no-unreachable": "error",
        },
    },
];
