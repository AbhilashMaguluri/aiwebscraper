var config = {
    content: ["./index.html", "./src/**/*.{ts,tsx}"],
    theme: {
        extend: {
            fontFamily: {
                display: ["Sora", "sans-serif"],
                body: ["Manrope", "sans-serif"],
                mono: ["JetBrains Mono", "monospace"],
            },
            colors: {
                ink: {
                    950: "#0D1A2D",
                    900: "#11223A",
                    800: "#173357",
                },
                tide: {
                    500: "#00A6A6",
                    400: "#42C9C9",
                    300: "#84E0E0",
                },
                amber: {
                    500: "#FF9B3D",
                    400: "#FFB46F",
                },
            },
            boxShadow: {
                panel: "0 20px 40px rgba(13, 26, 45, 0.16)",
            },
            animation: {
                "rise-in": "rise-in 500ms ease-out both",
                "pulse-glow": "pulse-glow 2.2s ease-in-out infinite",
            },
            keyframes: {
                "rise-in": {
                    "0%": { opacity: "0", transform: "translateY(10px)" },
                    "100%": { opacity: "1", transform: "translateY(0)" },
                },
                "pulse-glow": {
                    "0%, 100%": { boxShadow: "0 0 0 rgba(0, 166, 166, 0)" },
                    "50%": { boxShadow: "0 0 32px rgba(0, 166, 166, 0.3)" },
                },
            },
        },
    },
    plugins: [],
};
export default config;
