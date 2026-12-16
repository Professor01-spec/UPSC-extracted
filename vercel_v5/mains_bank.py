"""Daily Mains-style answer-writing prompts (discussion questions; no factual claims)."""
from datetime import date

QUESTIONS = [
    "Discuss the role of civil servants in strengthening cooperative federalism in India. (150 words)",
    "Examine the governance challenges behind recurring urban flooding in Indian cities and suggest reforms. (150 words)",
    "Critically analyse how Minimum Support Price policy influences cropping patterns. (150 words)",
    "What are the ethical dilemmas a district officer faces while balancing development projects and local community interests? (150 words)",
    "Evaluate the importance of judicial independence for a healthy democracy. (150 words)",
    "Discuss the significance of women's participation in local self-government for inclusive development. (150 words)",
    "How can technology improve transparency and accountability in public service delivery? Mention possible risks. (150 words)",
    "Analyse the relationship between economic growth and environmental sustainability in developing countries. (150 words)",
    "Discuss how regional disparities affect national integration, and suggest policy measures. (150 words)",
    "Critically examine the role of education in reducing social inequality. (150 words)",
    "What is meant by 'strategic autonomy' in foreign policy? Discuss its relevance for India. (150 words)",
    "Explain how climate change can become a threat multiplier for internal security. (150 words)",
    "Discuss the importance of emotional intelligence for administrators with suitable examples. (150 words)",
    "Examine the role of civil society in strengthening democratic accountability. (150 words)",
    "Discuss the challenges of ensuring food and nutrition security in a changing climate. (150 words)",
    "Analyse the impact of digital platforms on public opinion and democratic debate. (150 words)",
    "Critically assess the effectiveness of decentralised planning in achieving local development goals. (150 words)",
    "Discuss the need for a balance between privacy and security in the digital age. (150 words)",
    "Examine how urbanisation reshapes social relationships and cultural practices. (150 words)",
    "Discuss the role of ethics and probity in preventing corruption in public life. (150 words)",
    "Analyse the challenges of managing water resources in a federal framework. (150 words)",
    "Discuss the importance of renewable energy transition for energy security and development. (150 words)",
    "How do public-private partnerships help or hinder social sector delivery? Give a balanced view. (150 words)",
    "Examine the role of the media in a democracy and the ethical limits on its freedom. (150 words)",
    "Discuss why disaster preparedness requires coordination across levels of government. (150 words)",
    "Evaluate the role of skill development in addressing unemployment among the youth. (150 words)",
    "Discuss the idea of 'compassion' as a value in public administration with examples. (150 words)",
    "Analyse the consequences of demographic change for economic and social policy. (150 words)",
    "Examine the contribution of cooperative societies to rural development. (150 words)",
    "Discuss the importance of whistleblower protection in promoting integrity in governance. (150 words)",
]


def question_for_day(day: date) -> str:
    return QUESTIONS[(day - date(2026, 1, 1)).days % len(QUESTIONS)]
