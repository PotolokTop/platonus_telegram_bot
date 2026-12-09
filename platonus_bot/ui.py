from telegram import InlineKeyboardButton, InlineKeyboardMarkup

def button(text, data):
    return InlineKeyboardButton(text, callback_data=data)

def keyboard(rows):
    return InlineKeyboardMarkup(rows)
