from typing import Literal
from pydantic import BaseModel,Field,ConfigDict,model_validator

class JobFilters(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source:Literal['mohrss','boss_zhipin_research']='mohrss'
    title:str|None=Field(None,max_length=100)
    keyword:str|None=Field(None,max_length=100)
    region:str|None=Field(None,max_length=100)
    job_category:str|None=Field(None,max_length=100)
    education:str|None=Field(None,max_length=50)
    job_type:str|None=Field(None,max_length=50)
    salary_min_from:int|None=Field(None,ge=0)
    salary_min_to:int|None=Field(None,ge=0)
    salary_bucket:Literal['<3000','3000-5000','5000-8000','8000-12000','12000+']|None=None
    page:int=Field(1,ge=1)
    page_size:int=Field(20,ge=1,le=100)

    @model_validator(mode='after')
    def ranges(self):
        if self.salary_min_from is not None and self.salary_min_to is not None and self.salary_min_from>self.salary_min_to:
            raise ValueError('薪资下限起点不得大于终点')
        return self
