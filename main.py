# ==============================================================================
# PHASE 1: IMPORTS & STRUCTURE 
# ==============================================================================
import os 
import io 
import json
from pydantic import BaseModel, Field # For robust structured output

# Telegram & PDF imports
import fitz 
from telegram import Update, error
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# AI imports
from google import genai
from google.genai import types

# =================================================================
#  STEP 1: PASTE YOUR TELEGRAM TOKEN HERE (Securely use env var for GEMINI)
# =================================================================
TELEGRAM_BOT_TOKEN = "8510287226:AAGCcZ4huHRAqe3IZJimnFTp-XUFHVnbbjI" 
# NOTE: The GEMINI_API_KEY is read securely from your Terminal (environment variable)
# =================================================================

# --- Data Structure: Pydantic Model (EXPLANATION REMOVED) ---
class QuizQuestion(BaseModel):
    question: str = Field(description="The full text of the question.")
    options: list[str] = Field(description="A list of 4 possible answer choices.")
    # We use 'correct_option_index' for clear mapping to Telegram's poll requirement
    correct_option_index: int = Field(description="The zero-based index of the correct answer in the 'options' list (e.g., 0, 1, 2, or 3).")
    # Explanation field is now GONE.

# The entire list of quizzes
class QuizList(BaseModel):
    quiz_list: list[QuizQuestion] = Field(description="A list of multiple-choice questions extracted from the text.")


# --- Core Functions ---

def extract_text_from_pdf_in_memory(file_bytes_io: io.BytesIO) -> str:
    """Extracts text content from a PDF stored in memory using PyMuPDF."""
    text = ""
    try:
        pdf_document = fitz.open(stream=file_bytes_io, filetype="pdf")
        
        pages_to_read = min(pdf_document.page_count, 50)
        for i in range(pages_to_read):
            text += pdf_document.load_page(i).get_text() + "\n\n"
        
        pdf_document.close()
        
    except Exception as e:
        print(f"Error reading PDF with PyMuPDF: {e}")
        return ""
    return text


def generate_mcqs_from_text(pdf_text):
    """Uses Gemini to convert the raw text into a structured Pydantic model."""
    
    # 1. Initialize Client and Check Key
    if 'GEMINI_API_KEY' not in os.environ:
         raise ValueError("GEMINI_API_KEY environment variable is not set. Please use the 'export' command in your terminal.")
    
    client = genai.Client()
    
    # 2. Define the Prompt (EXPLANATION REMOVED)
    prompt = (
        "The following text contains lecture notes or Multiple-Choice Questions (MCQs). "
        "Your task is to either extract the existing MCQs or generate new ones based on the text "
        "and structure them into the requested JSON schema. The question must be max 200 characters. "
        "For each question, provide 4 options and the correct answer index. Do not provide any explanation field. "
        "Strictly limit the output to the JSON array. The text is:\n\n" + pdf_text
    )

    try:
        # 3. Call the AI, enforcing the Pydantic schema
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=QuizList, # Uses the Pydantic model
            )
        )
        
        # 4. Validate and parse the JSON output using Pydantic
        quiz_list = QuizList.model_validate_json(response.text)
        return quiz_list.quiz_list
        
    except Exception as e:
        print(f"AI generation or JSON validation error: {e}")
        return []

# --- Telegram Handlers ---

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the /start command."""
    await update.message.reply_text("Hello! I'm your **PDF to Quiz Bot**. Send me a PDF file and I will convert it into an interactive Telegram Quiz Poll.", parse_mode='Markdown')

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the uploaded PDF document."""
    if not (update.message.document and update.message.document.mime_type == 'application/pdf'):
        await update.message.reply_text("Please upload a **PDF file** to start the conversion.", parse_mode='Markdown')
        return
        
    chat_id = update.effective_chat.id
    
    await context.bot.send_message(
        chat_id=chat_id,
        text="PDF received. Processing, please wait (this may take 10-30 seconds)..."
    )

    try:
        # 1. Download the file into memory (Secure and fast)
        file_obj = await context.bot.get_file(update.message.document.file_id)
        file_bytes = io.BytesIO()
        await file_obj.download_to_memory(file_bytes) 
        file_bytes.seek(0)
        
        # 2. Extract text from memory
        pdf_text = extract_text_from_pdf_in_memory(file_bytes)

        if not pdf_text:
            await context.bot.send_message(
                chat_id=chat_id,
                text="❌ **Error:** Could not extract usable text from the PDF. It might be a scanned image.", 
                parse_mode='Markdown'
            )
            return

        mcq_list = generate_mcqs_from_text(pdf_text)
        
        if mcq_list:
            await context.bot.send_message(
                chat_id=chat_id,
                text=f"✅ **Success!** Extracted **{len(mcq_list)}** questions. Starting quiz polls now...", 
                parse_mode='Markdown'
            )
             
            # 3. Send MCQs as Telegram Quiz Polls
            for i, mcq in enumerate(mcq_list):
                try:
                    # Final safety checks before sending
                    if len(mcq.question) > 255:
                         mcq.question = mcq.question[:252] + "..." # Truncate long questions
                    
                    if len(mcq.options) < 2 or mcq.correct_option_index >= len(mcq.options):
                        raise ValueError("Invalid number of options or correct index.")
                        
                    # Explanation is no longer needed here, but the send_poll function still requires it.
                    # We send a placeholder to satisfy the Telegram API.
                    placeholder_explanation = "Answer revealed after voting."

                    await context.bot.send_poll(
                        chat_id=chat_id,
                        question=f"Quiz Q{i+1}: {mcq.question}",
                        options=mcq.options,
                        type='quiz',
                        correct_option_id=mcq.correct_option_index,
                        explanation=placeholder_explanation, # Sending placeholder now
                        is_anonymous=False, 
                    )
                except Exception as poll_e:
                    print(f"Poll Creation Error: {poll_e}")
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=f"⚠️ **Warning:** Failed to create poll for Q{i+1}. The AI's output might be too long. Error: {poll_e}", 
                        parse_mode='Markdown'
                    )
                    # Fallback: Send as text if poll fails (using available data)
                    text_message = (
                        f"**Question {i+1} (Poll Failed):**\n{mcq.question}\n"
                        f"A. {mcq.options[0]}\nB. {mcq.options[1]}\n"
                        f"Correct Answer Index: {mcq.correct_option_index}"
                    )
                    await context.bot.send_message(chat_id=chat_id, text=text_message, parse_mode='Markdown')
            
            await context.bot.send_message(chat_id=chat_id, text="🎉 **All quizzes are complete!**", parse_mode='Markdown')
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                text="❌ **Error:** AI failed to convert the text into a structured quiz. The PDF content might be insufficient.", 
                parse_mode='Markdown'
            )
            
    except ValueError as ve:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"❌ **Configuration Error:** {ve}", 
            parse_mode='Markdown'
        )
    except Exception as e:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"❌ **An unexpected error occurred:** {e}", 
            parse_mode='Markdown'
        )
        print(f"Unhandled Error: {e}")


# --- Main Bot Logic ---
def main():
    """Starts the bot application."""
    if TELEGRAM_BOT_TOKEN == "PASTE_YOUR_TELEGRAM_BOT_TOKEN_HERE":
        print("!!! ERROR: Please replace the placeholder Telegram Token in the code before running. !!!")
        return
        
    if 'GEMINI_API_KEY' not in os.environ:
         print("!!! WARNING: GEMINI_API_KEY environment variable is NOT set. AI functions will fail. Use 'export GEMINI_API_KEY=...' !!!")

    print("Starting bot...")
    app = Application.builder().token(TELEGRAM_BOT_TOKEN).build()
    
    # Register handlers
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document)) 

    print("Bot is running! Go to your Telegram chat to interact.")
    app.run_polling(poll_interval=1)

if __name__ == '__main__':
    main()