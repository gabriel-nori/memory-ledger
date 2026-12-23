"""The smallest useful plugin: one hook, one UI action, one permission."""


def register(ctx):
    ctx.register("hook", "message.receive", lambda ev: on_message(ctx, ev))
    ctx.register("action", "ping", lambda c, payload: {"message": "Hello from the plugin."})


def on_message(ctx, event):
    text = str(event.get("text", "")).strip()
    prefix = str(ctx.config.get("prefix", "todo:"))
    if prefix and text.lower().startswith(prefix.lower()):
        title = text[len(prefix):].strip()
        if title:
            ctx.tasks.add(title)          # gated by task.write
