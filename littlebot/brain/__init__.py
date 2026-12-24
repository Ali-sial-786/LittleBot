"""What the voices share for thinking: the text model (``text_model``: Claude with ChatGPT behind it), the Claude
provider (``providers.claude``), the prompts' pieces (``prompts``: the child's age, the emergency hints), who
LittleBot is (``identity``), what the family asked it to remember (``remembered``) and the face tags
(``face_actions``).

There is no conversation engine here any more: the old push-to-talk voice was removed, and the AI voice
(littlebot/assistant) and its fallback GPT-Live (littlebot/chatgpt/live.py) use these modules. See
docs/modules/brain.md.
"""
