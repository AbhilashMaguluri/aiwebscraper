import asyncio
from playwright.async_api import async_playwright

async def run():
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            print("Chromium Launch SUCCESS")
            await browser.close()
    except Exception as e:
        print(f"Chromium Launch FAILED: {e}")

if __name__ == "__main__":
    asyncio.run(run())
