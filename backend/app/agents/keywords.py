from typing import Any
from pydantic import BaseModel, Field
from app.agents.ai import AIUnavailable, ai_manager, redact_sensitive
from app.models.documents import Project


class KeywordItem(BaseModel):
    keyword: str = Field(min_length=2)
    category: str
    intent: str
    relevance: str
    content_topic: str


class KeywordPayload(BaseModel):
    keywords: list[KeywordItem] = Field(min_length=1, max_length=40)


async def research_keywords(project: Project, seed: str, language: str, country: str, context: str,
                            crawled_topics: str = "") -> tuple[list[dict[str, Any]], str]:
    system = "You are a careful SEO keyword ideation assistant. Suggest relevant phrases only. Never invent or estimate search volume, CPC, difficulty, rank, or traffic. Return JSON matching {keywords:[{keyword,category,intent,relevance,content_topic}]} with categories Primary, Secondary, Long-tail, or Question-based."
    prompt = (f"Website: {project.website_url}\nProject context: {context or project.description or 'Not provided'}\n"
              f"Seed phrase: {seed}\nTarget language: {language}\nTarget country: {country or 'Not specified'}\n"
              f"Crawled page titles and headings: {redact_sensitive(crawled_topics[:5000]) or 'No crawl data saved yet'}\n"
              "Use crawled topics as topical context, but do not claim rankings or live search metrics. "
              "Give 10 to 20 distinct, natural suggestions. Mark commercial, informational, navigational, or transactional intent.")
    try:
        response = await ai_manager.generate(system, prompt, KeywordPayload)
        return [item.model_dump() for item in KeywordPayload.model_validate(response.content).keywords], response.provider
    except AIUnavailable:
        words = seed.strip()
        suggestions = [
            KeywordItem(keyword=words, category="Primary", intent="informational", relevance="Directly matches the supplied seed phrase.", content_topic=f"Guide to {words}"),
            KeywordItem(keyword=f"what is {words}", category="Question-based", intent="informational", relevance="Common question form built from the seed phrase.", content_topic=f"What is {words}?"),
            KeywordItem(keyword=f"how to choose {words}", category="Long-tail", intent="commercial", relevance="Specific evaluation phrase based on the seed.", content_topic=f"How to choose {words}"),
            KeywordItem(keyword=f"{words} guide", category="Secondary", intent="informational", relevance="Related guide phrase based on the seed.", content_topic=f"Complete {words} guide"),
        ]
        return [item.model_dump() for item in suggestions], "rule-based"

