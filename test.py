
# import os

# from dotenv import load_dotenv
# from groq import Groq

# load_dotenv()

# api_key = os.getenv("GROQ_API_KEY")

# if not api_key:
#     raise RuntimeError("GROQ_API_KEY is not set in .env")

# client = Groq(api_key=api_key)

# response = client.chat.completions.create(
#     model=os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
#     messages=[
#         {
#             "role": "user",
#             "content": "Hello! Introduce yourself."
#         }
#     ],
# )

# print(response.choices[0].message.content)




import os
from dotenv import load_dotenv
from groq import Groq

# Load .env from current project folder
load_dotenv(override=True)

api_key = os.getenv("GROQ_API_KEY")

if not api_key:
    raise RuntimeError("GROQ_API_KEY missing in .env")

# Explicitly set the correct API base URL
client = Groq(
    api_key=api_key,
    base_url="https://api.groq.com"
)

model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")

try:
    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": "Hello! Introduce yourself."
            }
        ]
    )

    print("\n--- AI RESPONSE ---\n")
    print(response.choices[0].message.content)

except Exception as e:
    print(f"\nError: {e}")
