from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QWidget, QTextEdit, QScrollArea
)
import openai
import os
from datetime import datetime
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

class FeedbackGenerator(QThread):
    """Background thread to generate AI feedback without blocking UI"""
    feedback_ready = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    
    def __init__(self, performance_data):
        super().__init__()
        self.performance_data = performance_data
        
    def run(self):
        try:
            # Initialize OpenAI client
            client = openai.OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
            
            # Prepare the prompt
            prompt = self._build_prompt()
            
            # Call OpenAI API
            response = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[
                    {
                        "role": "system",
                        "content": "You are an expert dance instructor providing constructive feedback on choreography practice. Be encouraging but honest, specific about mistakes, and provide actionable advice."
                    },
                    {
                        "role": "user",
                        "content": prompt
                    }
                ],
                max_tokens=500,
                temperature=0.7
            )
            
            feedback = response.choices[0].message.content
            self.feedback_ready.emit(feedback)
            
        except Exception as e:
            self.error_occurred.emit(f"Error generating feedback: {str(e)}")
    
    def _build_prompt(self):
        """Build a detailed prompt from performance data"""
        data = self.performance_data
        
        # Calculate statistics
        total_segments = len(data['segments'])
        correct_segments = sum(1 for s in data['segments'] if s['correct'])
        accuracy = (correct_segments / total_segments * 100) if total_segments > 0 else 0
        
        # Find problematic time ranges
        wrong_periods = []
        current_wrong = None
        
        for seg in data['segments']:
            if not seg['correct']:
                if current_wrong is None:
                    current_wrong = {'start': seg['timestamp'], 'end': seg['timestamp']}
                else:
                    current_wrong['end'] = seg['timestamp']
            else:
                if current_wrong is not None:
                    wrong_periods.append(current_wrong)
                    current_wrong = None
        
        if current_wrong is not None:
            wrong_periods.append(current_wrong)
        
        # Build prompt
        prompt = f"""I practiced a dance choreography and here are my performance metrics:

**Session Duration**: {data['duration']:.1f} seconds
**Overall Accuracy**: {accuracy:.1f}% ({correct_segments}/{total_segments} segments correct)
**Video Duration**: {data['video_duration']:.1f} seconds
**Practice Mode**: {'Slow motion (0.5x)' if data.get('used_slow_motion') else 'Normal speed'}

"""
        
        if wrong_periods:
            prompt += "**Sections where I struggled** (timestamps):\n"
            for i, period in enumerate(wrong_periods[:5], 1):  # Limit to top 5
                duration = period['end'] - period['start']
                prompt += f"{i}. {self._format_timestamp(period['start'])} - {self._format_timestamp(period['end'])} ({duration:.1f}s)\n"
        else:
            prompt += "I maintained correct form throughout the entire session!\n"
        
        prompt += f"""
**Additional Context**:
- Paused/Resumed: {data['pause_count']} times
- Seeked/Rewound: {data['seek_count']} times
- Average error when incorrect: {data['avg_error']:.3f} units

Please provide:
1. A brief assessment of my performance
2. Specific areas that need improvement (with timestamps if relevant)
3. 2-3 actionable tips to improve my technique
4. Encouragement and next steps

Keep the feedback concise (under 300 words) and motivating."""
        
        return prompt
    
    def _format_timestamp(self, seconds):
        """Format seconds as MM:SS"""
        mins = int(seconds // 60)
        secs = int(seconds % 60)
        return f"{mins:02d}:{secs:02d}"


class PopupDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, performance_tracker=None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint)

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self.resize(500, 600)
        
        self.performance_tracker = performance_tracker
        self.feedback_thread = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        card = QFrame(self)
        card.setObjectName("card")
        card.setStyleSheet("""
            #card {
                background: #121212;
                border-radius: 12px;
                border: 1px solid #36434F;
            }
            QPushButton#Back {
                border: none; 
                padding: 6px 10px; 
                font-size: 18px;
                color: white;
            }
            QLabel {
                color: white;
            }
        """)
        outer.addWidget(card)

        v = QVBoxLayout(card)
        v.setContentsMargins(16, 16, 16, 16)
        v.setSpacing(12)

        # Header
        header = QHBoxLayout()
        back = QPushButton("←", card, objectName="Back")
        back.setStyleSheet("""
            QPushButton {
                background-color: #36434F;
                border-radius: 15px;
                height: 30px;
                width: 30px;
                font-size: 18px;
                color: white;
            }
            QPushButton:hover {
                background-color: #4a5866;
            }
        """)
        back.clicked.connect(self.close)
        header.addWidget(back)
        
        title = QLabel("Performance Feedback", self)
        title.setStyleSheet("font-size: 18px; font-weight: bold; color: white;")
        header.addWidget(title)
        header.addStretch(1)
        v.addLayout(header)

        # Performance Stats
        stats_frame = QFrame(self)
        stats_frame.setStyleSheet("""
            QFrame {
                background: #1e1e1e;
                border-radius: 8px;
                padding: 12px;
            }
        """)
        stats_layout = QVBoxLayout(stats_frame)
        
        self.stats_label = QLabel("Loading statistics...", self)
        self.stats_label.setStyleSheet("color: #729EBA; font-size: 13px;")
        self.stats_label.setWordWrap(True)
        stats_layout.addWidget(self.stats_label)
        
        v.addWidget(stats_frame)

        # Feedback Display Area
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("""
            QScrollArea {
                border: 1px solid #36434F;
                border-radius: 8px;
                background: #1e1e1e;
            }
            QScrollBar:vertical {
                background: #1e1e1e;
                width: 10px;
                border-radius: 5px;
            }
            QScrollBar::handle:vertical {
                background: #36434F;
                border-radius: 5px;
            }
        """)
        
        self.feedback_text = QTextEdit(self)
        self.feedback_text.setReadOnly(True)
        self.feedback_text.setStyleSheet("""
            QTextEdit {
                background: transparent;
                color: white;
                border: none;
                font-size: 13px;
                padding: 12px;
            }
        """)
        self.feedback_text.setText("🤖 Analyzing your performance...\n\nPlease wait while AI reviews your dance session.")
        
        scroll.setWidget(self.feedback_text)
        v.addWidget(scroll, stretch=1)

        # Generate button
        self.generate_btn = QPushButton("Generate New Feedback", self)
        self.generate_btn.setStyleSheet("""
            QPushButton {
                background-color: #729EBA;
                color: white;
                border-radius: 8px;
                padding: 10px;
                font-size: 14px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #5a7d94;
            }
            QPushButton:disabled {
                background-color: #36434F;
                color: #666;
            }
        """)
        self.generate_btn.clicked.connect(self.regenerate_feedback)
        v.addWidget(self.generate_btn)

        # Auto-generate on open
        self.load_and_generate_feedback()

    def load_and_generate_feedback(self):
        """Load performance data and generate AI feedback"""
        if self.performance_tracker is None:
            self.feedback_text.setText("⚠️ No performance data available.\n\nStart practicing to receive feedback!")
            self.stats_label.setText("No data recorded yet.")
            return
        
        # Get performance data
        perf_data = self.performance_tracker.get_summary()
        
        # Update stats display
        self.update_stats_display(perf_data)
        
        # Generate AI feedback
        self.generate_feedback(perf_data)
    
    def update_stats_display(self, data):
        """Update the statistics display"""
        total = len(data['segments'])
        correct = sum(1 for s in data['segments'] if s['correct'])
        accuracy = (correct / total * 100) if total > 0 else 0
        
        stats_text = f"""📊 Session: {data['duration']:.0f}s  |  ✓ Accuracy: {accuracy:.0f}%  |  🎯 {correct}/{total} correct"""
        self.stats_label.setText(stats_text)
    
    def generate_feedback(self, perf_data):
        """Generate AI feedback in background thread"""
        self.feedback_text.setText("🤖 Analyzing your performance...\n\nPlease wait while AI reviews your dance session.")
        self.generate_btn.setEnabled(False)
        
        # Start background thread
        self.feedback_thread = FeedbackGenerator(perf_data)
        self.feedback_thread.feedback_ready.connect(self.display_feedback)
        self.feedback_thread.error_occurred.connect(self.display_error)
        self.feedback_thread.start()
    
    def display_feedback(self, feedback):
        """Display the generated feedback"""
        self.feedback_text.setText(feedback)
        self.generate_btn.setEnabled(True)
    
    def display_error(self, error_msg):
        """Display error message"""
        self.feedback_text.setText(f"❌ {error_msg}\n\nPlease check:\n• OpenAI API key is set (OPENAI_API_KEY environment variable)\n• Internet connection is active\n• API quota is available")
        self.generate_btn.setEnabled(True)
    
    def regenerate_feedback(self):
        """Regenerate feedback on button click"""
        self.load_and_generate_feedback()


class ScrimOverlay(QWidget):
    """Dark transparent background that closes when clicked."""
    def __init__(self, parent: QWidget, popup: PopupDialog):
        super().__init__(parent)
        self.popup = popup
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("background: rgba(0, 0, 0, 180);")
        self.setGeometry(parent.rect())

        self.show()

        # Center popup
        g = parent.geometry()
        popup.move(g.center() - popup.rect().center())
        popup.show()

    def mousePressEvent(self, event):
        """Close on click outside popup"""
        if not self.popup.geometry().contains(event.pos()):
            self.popup.close()
            self.close()


class PerformanceTracker:
    """Tracks user performance throughout the session"""
    
    def __init__(self):
        self.segments = []  # List of {timestamp, correct, error_value}
        self.session_start = None
        self.pause_count = 0
        self.seek_count = 0
        self.last_position = 0
        self.video_duration = 0
        self.used_slow_motion = False
    
    def start_session(self, video_duration):
        """Start a new tracking session"""
        self.session_start = datetime.now()
        self.video_duration = video_duration
        self.segments.clear()
        self.pause_count = 0
        self.seek_count = 0
        self.last_position = 0
        self.used_slow_motion = False
    
    def record_comparison(self, timestamp_ms, is_correct, error_value):
        """Record a single comparison result"""
        timestamp_sec = timestamp_ms / 1000.0
        self.segments.append({
            'timestamp': timestamp_sec,
            'correct': is_correct,
            'error': error_value
        })
        self.last_position = timestamp_ms
    
    def record_pause(self):
        """Record when user pauses"""
        self.pause_count += 1
    
    def record_seek(self, from_ms, to_ms):
        """Record when user seeks/rewinds"""
        # Only count as seek if significant jump (>2 seconds)
        if abs(to_ms - from_ms) > 2000:
            self.seek_count += 1
    
    def record_slow_motion(self):
        """Record when user uses slow motion"""
        self.used_slow_motion = True
    
    def get_summary(self):
        """Get summary of performance for AI analysis"""
        if not self.segments:
            return {
                'duration': 0,
                'video_duration': self.video_duration / 1000.0,
                'segments': [],
                'pause_count': self.pause_count,
                'seek_count': self.seek_count,
                'avg_error': 0,
                'used_slow_motion': self.used_slow_motion
            }
        
        duration = (datetime.now() - self.session_start).total_seconds() if self.session_start else 0
        incorrect_segments = [s for s in self.segments if not s['correct']]
        avg_error = sum(s['error'] for s in incorrect_segments) / len(incorrect_segments) if incorrect_segments else 0
        
        return {
            'duration': duration,
            'video_duration': self.video_duration / 1000.0,
            'segments': self.segments,
            'pause_count': self.pause_count,
            'seek_count': self.seek_count,
            'avg_error': avg_error,
            'used_slow_motion': self.used_slow_motion
        }