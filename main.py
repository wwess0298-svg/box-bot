import os
import re
import json
import time
import uuid
import html
import shutil
import base64
import struct
import asyncio
import tempfile
import subprocess
import ssl
import urllib.error
import urllib.parse
import urllib.request

import yt_dlp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# ============================== الإعدادات ==============================
# هات API_ID و API_HASH من https://my.telegram.org  (قسم API development tools)
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
