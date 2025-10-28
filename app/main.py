from fastapi import FastAPI, Query
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, func
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import requests
import time
from typing import List, Dict
from datetime import datetime
from contextlib import asynccontextmanager

from config import settings
from constants import OS_CATEGORIES

# ==================== 데이터베이스 설정 ====================
engine = create_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

class Document(Base):
    __tablename__ = "os_docs"
    
    id = Column(Integer, primary_key=True)
    page_id = Column(Integer, unique=True, index=True)
    title = Column(String(500), unique=True, index=True)
    category = Column(String(200))
    url = Column(Text)
    content = Column(Text)
    original_chunk = Column(Text)
    word_count = Column(Integer)
    created_at = Column(DateTime, default=datetime.utcnow)

# ==================== 전역 상태 ====================
collection_stats = {
    "status": "not_started",
    "total_categories": 0,
    "processed_categories": 0,
    "total_pages_found": 0,
    "pages_collected": 0,
    "pages_saved": 0,
    "failed": 0,
    "current_category": ""
}

# ==================== Wikipedia 수집 (한국어 전용) ====================
class WikiCollector:
    def __init__(self):
        self.api_url = "https://ko.wikipedia.org/w/api.php"
        self.headers = {
            'User-Agent': 'WikipediaOSIngester/1.0 (Educational Purpose)'
        }
    
    def get_category_pages_with_pagination(self, category: str) -> List[Dict]:
        """카테고리의 모든 페이지 가져오기 (페이지네이션 처리)"""
        pages = []
        continue_token = None
        
        while True:
            params = {
                'action': 'query',
                'list': 'categorymembers',
                'cmtitle': f'분류:{category}',
                'cmlimit': 'max',
                'cmtype': 'page',
                'format': 'json'
            }
            
            if continue_token:
                params['cmcontinue'] = continue_token
            
            try:
                response = requests.get(
                    self.api_url,
                    params=params,
                    headers=self.headers,
                    timeout=15
                )
                
                if response.status_code != 200:
                    print(f"  ✗ HTTP {response.status_code}")
                    break
                
                data = response.json()
                members = data.get('query', {}).get('categorymembers', [])
                
                for member in members:
                    if member.get('ns') == 0:
                        pages.append({
                            'pageid': member.get('pageid'),
                            'title': member.get('title')
                        })
                
                if 'continue' in data:
                    continue_token = data['continue'].get('cmcontinue')
                    time.sleep(0.2)
                else:
                    break
                    
            except Exception as e:
                print(f"  ✗ 오류: {e}")
                break
        
        return pages
    
    def get_page_content_single(self, page_id: int, title: str) -> Dict:
        """단일 페이지의 내용 가져오기 (개선된 버전)"""
        params = {
            'action': 'query',
            'pageids': page_id,
            'prop': 'extracts|info',
            'explaintext': True,
            'exlimit': 1,
            'inprop': 'url',
            'format': 'json',
            'formatversion': 2  # 더 나은 JSON 형식
        }
        
        try:
            response = requests.get(
                self.api_url,
                params=params,
                headers=self.headers,
                timeout=15
            )
            
            if response.status_code != 200:
                return None
            
            data = response.json()
            pages = data.get('query', {}).get('pages', [])
            
            if not pages or len(pages) == 0:
                return None
            
            page_data = pages[0]
            
            # extract 필드가 없거나 비어있는 경우
            if 'extract' not in page_data or not page_data.get('extract'):
                print(f"    ⚠️  내용 없음: {title}")
                return None
            
            content = page_data['extract']
            
            # 내용이 너무 짧은 경우 제외
            if len(content.strip()) < 50:
                print(f"    ⚠️  내용 너무 짧음: {title}")
                return None
            
            return {
                'page_id': page_id,
                'title': title,
                'url': page_data.get('fullurl', f"https://ko.wikipedia.org/wiki/{title.replace(' ', '_')}"),
                'content': content,
                'original_chunk': content,
                'word_count': len(content.split())
            }
            
        except Exception as e:
            print(f"    ✗ 수집 실패 ({title}): {e}")
            return None
    
    def get_page_content_batch(self, page_ids: List[int], titles: Dict[int, str]) -> List[Dict]:
        """여러 페이지의 내용을 한 번에 가져오기 (개선된 버전)"""
        if not page_ids:
            return []
        
        # 최대 20개씩 처리 (50개는 너무 많을 수 있음)
        page_ids_str = '|'.join(map(str, page_ids[:20]))
        
        params = {
            'action': 'query',
            'pageids': page_ids_str,
            'prop': 'extracts|info',
            'explaintext': True,
            'exintro': False,  # 전체 내용 가져오기
            'inprop': 'url',
            'format': 'json',
            'formatversion': 2
        }
        
        try:
            response = requests.get(
                self.api_url,
                params=params,
                headers=self.headers,
                timeout=20
            )
            
            if response.status_code != 200:
                print(f"    ✗ HTTP {response.status_code}")
                return []
            
            data = response.json()
            pages_data = data.get('query', {}).get('pages', [])
            
            results = []
            for page_info in pages_data:
                page_id = page_info.get('pageid')
                
                if 'extract' in page_info and page_info.get('extract'):
                    content = page_info['extract']
                    
                    # 내용이 너무 짧은 경우 제외
                    if len(content.strip()) < 50:
                        continue
                    
                    results.append({
                        'page_id': page_id,
                        'title': page_info.get('title', titles.get(page_id, '')),
                        'url': page_info.get('fullurl', ''),
                        'content': content,
                        'original_chunk': content,
                        'word_count': len(content.split())
                    })
            
            return results
            
        except Exception as e:
            print(f"    ✗ 배치 수집 오류: {e}")
            return []
    
    def collect_all(self) -> List[Dict]:
        """모든 운영체제 관련 페이지 수집"""
        print("\n" + "="*60)
        print("한국어 Wikipedia 운영체제 문서 수집 시작")
        print("="*60)
        
        collection_stats["status"] = "collecting"
        collection_stats["total_categories"] = len(OS_CATEGORIES)
        
        # 1단계: 카테고리별 페이지 목록 수집
        print("\n[1단계] 카테고리별 페이지 목록 수집")
        print("-" * 60)
        
        all_pages = {}
        
        for idx, category in enumerate(OS_CATEGORIES, 1):
            collection_stats["current_category"] = category
            collection_stats["processed_categories"] = idx
            
            print(f"\n[{idx}/{len(OS_CATEGORIES)}] {category}")
            pages = self.get_category_pages_with_pagination(category)
            
            new_pages = 0
            for page in pages:
                page_id = page['pageid']
                if page_id not in all_pages:
                    all_pages[page_id] = {
                        'title': page['title'],
                        'category': category
                    }
                    new_pages += 1
            
            print(f"  ✓ {len(pages)}개 페이지 발견 (새로운 페이지: {new_pages}개)")
            collection_stats["total_pages_found"] = len(all_pages)
            
            time.sleep(0.3)
        
        print(f"\n총 {len(all_pages)}개의 고유 페이지 발견")
        
        if len(all_pages) == 0:
            print("⚠️  수집된 페이지가 없습니다")
            return []
        
        # 2단계: 페이지 내용 수집 (단일 처리 - 더 안정적)
        print("\n[2단계] 페이지 내용 수집 (단일 처리)")
        print("-" * 60)
        
        all_documents = []
        total_pages = len(all_pages)
        
        for idx, (page_id, page_info) in enumerate(all_pages.items(), 1):
            if idx % 50 == 0 or idx == total_pages:
                print(f"  진행: {idx}/{total_pages} ({collection_stats['pages_collected']}개 수집 완료)")
            
            # 단일 페이지 수집
            doc = self.get_page_content_single(page_id, page_info['title'])
            
            if doc:
                doc['category'] = page_info['category']
                all_documents.append(doc)
                collection_stats["pages_collected"] += 1
            else:
                collection_stats["failed"] += 1
            
            # Rate limiting
            time.sleep(0.15)
        
        print(f"\n✓ {len(all_documents)}개 페이지 내용 수집 완료")
        
        return all_documents

# ==================== FastAPI 앱 ====================
@asynccontextmanager
async def lifespan(app: FastAPI):
    print("\n" + "="*60)
    print("Wikipedia OS Ingester (한국어)")
    print("="*60)
    
    Base.metadata.create_all(bind=engine)
    print("✓ 데이터베이스 초기화 완료")
    
    # 데이터 수집
    collector = WikiCollector()
    documents = collector.collect_all()
    
    if not documents:
        print("\n⚠️  수집된 문서가 없습니다")
        yield
        return
    
    # DB에 저장
    print("\n[3단계] 데이터베이스 저장")
    print("-" * 60)
    
    collection_stats["status"] = "saving"
    db = SessionLocal()
    
    try:
        for doc in documents:
            try:
                existing = db.query(Document).filter(Document.page_id == doc['page_id']).first()
                if not existing:
                    db_doc = Document(**doc)
                    db.add(db_doc)
                else:
                    for key, value in doc.items():
                        setattr(existing, key, value)
                
                collection_stats["pages_saved"] += 1
                
                if collection_stats["pages_saved"] % 100 == 0:
                    db.commit()
                    print(f"  저장 중: {collection_stats['pages_saved']}/{len(documents)}")
                    
            except Exception as e:
                print(f"✗ 저장 오류: {e}")
                db.rollback()
        
        db.commit()
        
    finally:
        db.close()
    
    collection_stats["status"] = "completed"
    
    print("\n" + "="*60)
    print("✓ 수집 완료!")
    print("="*60)
    print(f"  - 처리한 카테고리: {collection_stats['processed_categories']}")
    print(f"  - 발견한 페이지: {collection_stats['total_pages_found']}")
    print(f"  - 수집 성공: {collection_stats['pages_collected']}")
    print(f"  - DB 저장: {collection_stats['pages_saved']}")
    print(f"  - 실패: {collection_stats['failed']}")
    print("="*60 + "\n")
    
    yield

app = FastAPI(title="Wikipedia OS Ingester (한국어)", lifespan=lifespan)

@app.get("/")
def root():
    return {
        "message": "Wikipedia 운영체제 문서 수집 (한국어)",
        "status": collection_stats["status"],
        "stats": {
            "categories_processed": collection_stats["processed_categories"],
            "pages_found": collection_stats["total_pages_found"],
            "pages_collected": collection_stats["pages_collected"],
            "pages_saved": collection_stats["pages_saved"],
            "failed": collection_stats["failed"]
        },
        "docs": "/docs"
    }

@app.get("/progress")
def get_progress():
    """수집 진행 상황"""
    return collection_stats

@app.get("/documents")
def get_documents(skip: int = 0, limit: int = 100, category: str = Query(None)):
    """저장된 문서 목록 조회"""
    db = SessionLocal()
    
    query = db.query(Document)
    if category:
        query = query.filter(Document.category == category)
    
    total = query.count()
    docs = query.offset(skip).limit(limit).all()
    db.close()
    
    return {
        "total": total,
        "showing": len(docs),
        "documents": [{
            "id": d.id,
            "page_id": d.page_id,
            "title": d.title,
            "category": d.category,
            "url": d.url,
            "word_count": d.word_count
        } for d in docs]
    }

@app.get("/statistics")
def get_statistics():
    """카테고리별 통계"""
    db = SessionLocal()
    
    total = db.query(Document).count()
    total_words = db.query(func.sum(Document.word_count)).scalar() or 0
    
    stats = db.query(
        Document.category,
        func.count(Document.id).label('count'),
        func.sum(Document.word_count).label('total_words')
    ).group_by(Document.category).all()
    
    recent = db.query(Document).order_by(Document.created_at.desc()).limit(10).all()
    
    db.close()
    
    return {
        "total_documents": total,
        "total_words": total_words,
        "by_category": [{
            "category": s.category,
            "count": s.count,
            "total_words": s.total_words or 0
        } for s in stats],
        "recent": [{
            "title": d.title,
            "category": d.category,
            "word_count": d.word_count
        } for d in recent]
    }

@app.get("/documents/{title}")
def get_document(title: str):
    """특정 문서 조회"""
    db = SessionLocal()
    doc = db.query(Document).filter(Document.title == title).first()
    db.close()
    
    if not doc:
        return {"error": "문서를 찾을 수 없습니다"}
    
    return {
        "page_id": doc.page_id,
        "title": doc.title,
        "category": doc.category,
        "url": doc.url,
        "word_count": doc.word_count,
        "content_preview": doc.content[:1000] + "..." if len(doc.content) > 1000 else doc.content,
        "full_content": doc.content
    }

@app.get("/search")
def search_documents(q: str = Query(..., description="검색어")):
    """문서 검색"""
    db = SessionLocal()
    
    results = db.query(Document).filter(
        (Document.title.ilike(f"%{q}%")) | 
        (Document.content.ilike(f"%{q}%"))
    ).limit(20).all()
    
    db.close()
    
    return {
        "query": q,
        "count": len(results),
        "results": [{
            "page_id": d.page_id,
            "title": d.title,
            "category": d.category,
            "url": d.url,
            "word_count": d.word_count
        } for d in results]
    }